import asyncio
import errno
import html
import json
import logging
import os
import re
import tempfile
import time
import xml.etree.ElementTree as ET
from collections import deque
from pathlib import Path
from string import punctuation

import aiohttp
import requests
from discord import AllowedMentions, HTTPException, NotFound, Object, Webhook, ui
from discord.utils import escape_markdown, escape_mentions
from requests.adapters import HTTPAdapter
from urllib3 import disable_warnings
from urllib3.exceptions import InsecureRequestWarning
from urllib3.util.retry import Retry

from .parser import Parser, discord_message_content, split_reply_marker


logger = logging.getLogger(__name__)


class tiplanet:
	PUBLIC_CHANNEL_ID = "0"
	DISCORD_MESSAGE_LIMIT = 2000
	REPLY_PREVIEW_LENGTH = 160
	REPLY_MARKDOWN_ESCAPES = re.compile(
		rf"(?P<ticks>`+)(?!`).*?(?<!`)(?P=ticks)(?!`)|\\(?P<escaped>[{re.escape(punctuation)}])", re.S
	)
	REPLY_LOOKUP_TIMEOUT = 3
	# Transient relay failures are retried on each poll before the message is skipped.
	MAX_RELAY_ATTEMPTS = 150
	HTTP_TIMEOUT = (5, 30)
	STATE_FILE = Path(__file__).resolve().parents[1] / "lastId.json"

	def __init__(self, config):
		self.session = requests.Session()
		self.session.mount("https://",
			HTTPAdapter(
				max_retries=Retry(
					total=config.REQUESTS.retry.total,
					status_forcelist=config.REQUESTS.retry.status_forcelist,
					allowed_methods=frozenset(method for method in config.REQUESTS.retry.method_whitelist
						if method in ("GET", "HEAD", "OPTIONS")) or {"GET"}
				)
			)
		)

		self.fullconfig = config
		self.config = config.TIPLANET
		self.parser = Parser(self.config)
		self.webhook = None
		# Serializes AJAXChat requests, which run in worker threads, with the bridge state they read and update.
		self.lock = asyncio.Lock()
		self.deletionQueue = deque(maxlen=config.SHARED.deletionQueueSize)
		self.mirroredReactions = set()
		self.reactionRows = {}
		self.loadLastIdFile()
		self.relayAttempts = {}
		self.login()
		self.connectionMsg = None


	def login(self):
		loginUrl = self.getUrl(self.config.login)

		payload = {
			'username': self.config.user.username,
			'password': self.config.user.password,
			'autologin': 'true',
			'viewonline': 'false',
			'redirect': '',
			'login': 'Connexion'
		}

		response = self.session.post(loginUrl, data=payload, verify=not self.config.localServer,
			timeout=self.HTTP_TIMEOUT)
		response.raise_for_status()
		self.lastLogin = time.monotonic()

	def refreshLogin(self):
		if self.config.keepAwake and time.monotonic() - self.lastLogin >= self.config.keepAwake:
			self.login()

	def logout(self):

		self.writeLastIdFile()
		logoutUrl = self.getUrl(self.config.logout)
		sid = self.session.cookies.get_dict().get(self.config.cookies.sid)
		if not sid:
			return
		payload = {
			'username': self.config.user.username,
			'password': self.config.user.password,
		}

		self.session.post(f"{logoutUrl}&sid={sid}", data=payload, timeout=self.HTTP_TIMEOUT).raise_for_status()

	def parseChatResponse(self, response):
		response.raise_for_status()
		root = ET.fromstring(response.text)
		if root.tag != "root":
			raise ValueError("Unexpected AJAXChat response")
		if root.find("./infos/info[@type='logout']") is not None:
			self.login()
			raise RuntimeError("AJAXChat session expired")
		if root.find("messages") is None:
			raise ValueError("AJAXChat response has no message list")
		return root

	def publicMessages(self, root):
		return [{
			"id": message.get("id"),
			"userId": message.get("userID"),
			"userRole": message.get("userRole"),
			"userName": message.findtext("username", ""),
			"content": message.findtext("text", "")
		} for message in root.findall("./messages/message")
			if message.get("channelID") == self.PUBLIC_CHANNEL_ID]

	def getChat(self):
		payload = {"lastID": self.lastId} if self.lastId is not None else {}
		chat = self.session.post(self.getUrl(self.config.chat), data=payload, timeout=self.HTTP_TIMEOUT)
		return self.publicMessages(self.parseChatResponse(chat))

	def getOnline(self):
		chat = self.session.get(self.getUrl(self.config.chat), timeout=self.HTTP_TIMEOUT)
		root = self.parseChatResponse(chat)
		return [{
			"username": user.text or "",
			"mobile": user.get("isMobile") == "1"
		} for user in root.findall("./users/user")]

	async def updateChat(self, bot):
		# The caller holds self.lock.
		messages = sorted(await asyncio.to_thread(self.getChat), key=lambda message: int(message["id"]))
		if self.lastId is None:
			self.checkpoint(messages[-1]["id"] if messages else 0)
			return

		for message in messages:
			message_id = int(message["id"])
			if message_id <= int(self.lastId):
				continue

			if not any(message_id == tp_id for tp_id, _, _ in self.deletionQueue):
				try:
					await self.relayChatMessage(message, bot)
				except Exception as error:
					attempts = self.relayAttempts.get(message_id, 0) + 1
					if self.isTransientRelayError(error) and attempts < self.MAX_RELAY_ATTEMPTS:
						# Keep the cursor here so the next poll retries this message first.
						self.relayAttempts = {message_id: attempts}
						raise
					logger.warning("Skipping chat message %s after %d attempt(s): %r", message_id, attempts, error)
			self.relayAttempts.pop(message_id, None)
			self.checkpoint(message["id"])

	@staticmethod
	def isTransientRelayError(error):
		if isinstance(error, (requests.ConnectionError, requests.Timeout, aiohttp.ClientError, asyncio.TimeoutError)):
			return True
		status = getattr(error, "status", None)
		return status == 429 or (isinstance(status, int) and status >= 500)

	@classmethod
	def fitDiscordMessage(cls, msg):
		# Discord counts UTF-16 code units; emoji and BBCode expansion can exceed the limit.
		encoded = msg.encode("utf-16-le")
		if len(encoded) <= 2 * cls.DISCORD_MESSAGE_LIMIT:
			return msg
		return encoded[:2 * (cls.DISCORD_MESSAGE_LIMIT - 1)].decode("utf-16-le", errors="ignore") + "…"

	def checkpoint(self, message_id):
		self.lastId = message_id
		self.writeLastIdFile()

	async def relayChatMessage(self, message, bot):
		user_id = int(message["userId"])
		content = message["content"]
		deletion = re.fullmatch(r"/delete ([0-9]+)", content.strip())
		if deletion and user_id == self.config.TiBotId:
			deleted_id = int(deletion[1])
			if self.reactionRows.pop(deleted_id, None) is None:
				self.reactionRows = {row_id: row for row_id, row in self.reactionRows.items() if row[0] != deleted_id}
				await self.deleteDiscordMessage(bot, deleted_id)
			return

		reaction = re.fullmatch(r"\[react=([1-9][0-9]{0,9})\] ([^\t\r\n]+)(?:\t([1-9][0-9]{0,19})\t[^\t\r\n]+)?", content)
		if reaction and int(reaction[1]) < int(message["id"]):
			target_id = int(reaction[1])
			if any(chat_id == target_id for chat_id, _, _ in self.deletionQueue):
				self.reactionRows[int(message["id"])] = (target_id, html.unescape(reaction[2]), reaction[3])
			return

		parent_id, content = split_reply_marker(content, int(message["id"]))
		message["content"] = content
		message["replyTo"] = parent_id
		message["avatar"] = f"https://tiplanet.org/forum/avatar.php?id={user_id}"
		if user_id in self.config.bots:
			match = re.match(r"^\[b]\[color=#?\w+]\[url=(?P<avatar>.+?)](?P<name>.+?)\[/url]\[/color]\[/b]: ", content)
			if match:
				message["avatar"] = f'https://cdn.discordapp.com/{match["avatar"]}'
				message["content"] = content[match.end():]
				message["userName"] = match["name"]

		await self.postDiscordMessage(message, bot)

	async def deleteDiscordMessage(self, bot, id):
		candidates = [ds_id for tp_id, ds_id, _ in self.deletionQueue if tp_id == int(id)]
		if not candidates:
			return
		channel = await bot.fetch_channel(self.fullconfig.SHOUTBOX.channel)
		try:
			await channel.delete_messages([Object(candidates[0])])
		except NotFound:
			# A deletion replay may have already removed the Discord copy.
			pass

	async def postDiscordMessage(self, message, bot):
		if not message.get("replyTo") and message["content"].split(' ')[0] in ('/login', '/logout') and self.config.sendConnections:
			msg = message["content"]

			if msg.startswith('/login'):
				emoji = '📥'

			if msg.startswith('/logout'):
				emoji = '⏰' if msg.endswith(' Timeout') else '📤'
			pseudo = self.parser.parse_basic(msg.replace('/login ', '').replace('/logout ', '').replace(' Timeout', ''))

			if self.connectionMsg is None:
				channel = await bot.fetch_channel(self.fullconfig.SHOUTBOX.channel)
				self.connectionMsg = await channel.send(f'{emoji} {pseudo}')
			else:
				content = self.connectionMsg.content.rstrip()

				if content.endswith(pseudo.strip()):
					content = f'{content[:-len(pseudo)-1]}{emoji} {pseudo}'
				else:
					content = f'{content}, {emoji} {pseudo}'
				await self.connectionMsg.edit(content=content)

			return

		role = message["userRole"]
		roleSuffix = f' {self.config.roles[role][0]}' if role in self.config.roles else ''

		msg = self.parser.parse_bbcode2markdown(message["content"], int(message["userId"]))
		if not msg:
			return

		self.connectionMsg = None

		jump_url, parent = None, None
		if message.get("replyTo"):
			jump_url, parent = await self.getDiscordReplyParent(bot, message["replyTo"])

		if self.webhook is None:
			self.webhook = Webhook.partial(self.config.webhook.id, self.config.webhook.token, client=bot)
		send_args = dict(
			wait=True,
			avatar_url=message['avatar'],
			username=f'{self.fullconfig.DEVPREFIX}{message["userName"]}{roleSuffix}',
			allowed_mentions=AllowedMentions(everyone=False, users=[await bot.fetch_user(self.config.notif[user]) for user in self.config.notif], roles=False, replied_user=False),
		)
		if parent is None:
			ds_msg = await self.sendDiscordReplyFallback(msg, jump_url, send_args)
		else:
			try:
				ds_msg = await self.webhook.send(view=self.buildDiscordReplyView(parent, jump_url, msg), **send_args)
			except HTTPException as error:
				if error.status != 400:
					raise
				logger.warning("Discord rejected the reply preview (%s); sending its jump link", error.code)
				ds_msg = await self.sendDiscordReplyFallback(msg, jump_url, send_args)

		if ds_msg is None:
			raise RuntimeError("Discord did not return a message ID")
		self.rememberMessage(int(message["id"]), ds_msg.id, "forum")

	async def sendDiscordReplyFallback(self, msg, jump_url, send_args):
		if jump_url:
			msg = f"[↪ Reply]({jump_url})\n{msg}"
		return await self.webhook.send(self.fitDiscordMessage(msg), **send_args)

	async def getDiscordReplyParent(self, bot, parent_id):
		discord_id = next((discord_id for chat_id, discord_id, _ in reversed(self.deletionQueue)
			if chat_id == parent_id), None)
		if discord_id is None:
			return None, None

		channel_id = self.fullconfig.SHOUTBOX.channel
		jump_url = None
		try:
			async with asyncio.timeout(self.REPLY_LOOKUP_TIMEOUT):
				channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
				guild = getattr(channel, "guild", None)
				if guild is None:
					return None, None
				jump_url = f"https://discord.com/channels/{guild.id}/{channel_id}/{discord_id}"
				return jump_url, await channel.fetch_message(discord_id)
		except NotFound:
			return None, None
		except (HTTPException, aiohttp.ClientError, TimeoutError):
			return jump_url, None

	def buildDiscordReplyView(self, parent, jump_url, msg):
		author = escape_markdown(escape_mentions(parent.author.display_name), ignore_links=False)
		# Escape any unescaped brackets because the name is now a Markdown link label.
		author = re.sub(r"(?<!\\)((?:\\\\)*)([\[\]])", r"\1\\\2", author)
		content = discord_message_content(parent, self.config.webhook.id, clean=True)
		# End the excerpt at a possible spoiler before flattening Discord formatting.
		visible, spoiler, _ = content.partition('||')
		# The source is already Markdown. Undo its escapes outside code before escaping the preview.
		visible = self.REPLY_MARKDOWN_ESCAPES.sub(lambda match: match['escaped'] or match[0], visible)
		excerpt = ' '.join(visible.split())
		if spoiler:
			excerpt = f'{excerpt} […]'.strip()
		if len(excerpt) > self.REPLY_PREVIEW_LENGTH:
			excerpt = excerpt[:self.REPLY_PREVIEW_LENGTH].rstrip() + '…'
		if not excerpt and parent.attachments:
			excerpt = "Attachment"
		lines = [f"[↪ {author}]({jump_url})"]
		if excerpt:
			lines.append(escape_markdown(escape_mentions(excerpt), ignore_links=False))
		view = ui.LayoutView(timeout=None)
		view.add_item(ui.Container(ui.TextDisplay('\n'.join(lines)), accent_color=0x209D92))
		view.add_item(ui.TextDisplay(self.fitDiscordMessage(msg)))
		return view

	def rememberMessage(self, chat_id, discord_id, source):
		self.deletionQueue.append((chat_id, discord_id, source))

	def postChatMessage(self, message, channel="Public", track=True):
		last_id = int(self.lastId or 0)
		payload = {
			"channelName": channel,
			"lastID": last_id,
			"getInfos": "userID",
			"text": message
		}
		response = self.session.post(self.getUrl(self.config.chat), data=payload, timeout=self.HTTP_TIMEOUT)
		root = self.parseChatResponse(response)
		if not track:
			return None

		user_id = root.findtext("./infos/info[@type='userID']")
		if not user_id:
			raise RuntimeError("AJAXChat did not identify the sending account")

		expected = self.storedMessageText(message)
		known_ids = {tp_id for tp_id, _, _ in self.deletionQueue}
		matching_ids = [int(row["id"]) for row in self.publicMessages(root)
			if row["userId"] == user_id and html.unescape(row["content"]) == expected
			and int(row["id"]) > last_id and int(row["id"]) not in known_ids]
		if len(matching_ids) != 1:
			raise RuntimeError("AJAXChat did not identify a unique posted message")
		return matching_ids[0]

	UNSAFE_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

	def storedMessageText(self, message):
		# Mirror AJAXChat::trimMessageText() and insertCustomMessage() for ordinary messages.
		text = self.UNSAFE_CHARACTERS.sub("", message).strip(" \t\n\r\0\v")
		text = text[:self.config.messageMaxLength]
		for original, replacement in (('\\"', '"'), ('&quot;', '"'), ('&amp;', '&'), ('&gt;', '>'), ('&lt;', '<')):
			text = text.replace(original, replacement)
		return text

	def postReaction(self, target_id, value, reactor_id, reactor_name):
		payload = {
			'lastID': self.lastId or 0,
			'channelName': 'Public',
			'text': f'[react={target_id}] {value}',
			'reactionDiscordID': reactor_id,
			'reactionDiscordName': reactor_name,
		}
		response = self.session.post(self.getUrl(self.config.chat), data=payload,
			headers={'X-Requested-With': 'XMLHttpRequest'}, timeout=self.HTTP_TIMEOUT)
		self.parseChatResponse(response)

	def deleteChatMessage(self, id):
		payload = {
			"delete": id
		}
		chat = self.session.post(self.getUrl(self.config.chat), data=payload, timeout=self.HTTP_TIMEOUT)
		self.parseChatResponse(chat)

	def getUrl(self, url):
		return f"https://{self.config.host}{url}"

	def loadLastIdFile(self):
		if self.config.localServer:
			disable_warnings(InsecureRequestWarning)
			self.lastId = 0
			return

		try:
			state = self.STATE_FILE.read_text(encoding="utf-8")
		except FileNotFoundError:
			self.lastId = None
			return
		data = json.loads(state) if state.strip() else {}
		self.lastId = data.get("lastId")
		for chat_id, discord_id, *source in data.get("deletionQueue", []):
			self.rememberMessage(int(chat_id), int(discord_id), source[0] if source else "forum")

		self.mirroredReactions.update((int(chat_id), emoji) for chat_id, emoji in data.get("mirroredReactions", []))
		self.reactionRows.update({int(row_id): (int(target_id), value, actor)
			for row_id, target_id, value, actor in data.get("reactionRows", [])})

	def writeLastIdFile(self):
		mapped = {chat_id for chat_id, _, _ in self.deletionQueue}
		self.reactionRows = {row_id: row for row_id, row in self.reactionRows.items() if row[0] in mapped}
		state = json.dumps({"lastId": self.lastId, "deletionQueue": list(self.deletionQueue),
			"mirroredReactions": sorted(self.mirroredReactions),
			"reactionRows": [[row_id, *row] for row_id, row in self.reactionRows.items()]})
		fd, temporary = tempfile.mkstemp(dir=self.STATE_FILE.parent, prefix=".lastId.")
		try:
			with os.fdopen(fd, "w", encoding="utf-8") as file:
				file.write(state)
				file.flush()
				os.fsync(file.fileno())
			try:
				os.replace(temporary, self.STATE_FILE)
			except OSError as error:
				if error.errno != errno.EBUSY:
					raise
				# Docker Compose can bind mount lastId.json as a single file.
				with self.STATE_FILE.open("r+", encoding="utf-8") as mounted:
					mounted.write(state)
					mounted.truncate()
					mounted.flush()
					os.fsync(mounted.fileno())
		finally:
			if os.path.exists(temporary):
				os.unlink(temporary)
