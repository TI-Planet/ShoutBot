import json
import os
import re
import xml.etree.ElementTree as ET

import requests
from discord import AllowedMentions, Object, RequestsWebhookAdapter, Webhook
from requests.adapters import HTTPAdapter
from requests.packages.urllib3.util.retry import Retry

from .libs.setInterval import setInterval
from .parser import Parser


class tiplanet:
	PUBLIC_CHANNEL_ID = "0"
	HTTP_TIMEOUT = (5, 30)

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
		self.webhook = Webhook.partial(self.config.webhook.id, self.config.webhook.token, adapter=RequestsWebhookAdapter())
		# self.lastId = None
		self.loadLastIdFile()
		self.deletionQueue = [(0, 0) for i in range(config.SHARED.deletionQueueSize)]
		self.deletionQueueIndex = 0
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
		self.keepAwake = setInterval(self.login, self.config.keepAwake)

	def logout(self):

		self.writeLastIdFile()
		logoutUrl = self.getUrl(self.config.logout)
		sid = self.session.cookies.get_dict()[self.config.cookies.sid]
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
		messages = self.getChat()
		lastId = messages[-1]["id"]

		if self.lastId is None:
			self.lastId = lastId

		# keep recent content only
		latestMsg = [m for m in messages if int(m["id"]) > int(self.lastId)]
		messages = []
		for msg in latestMsg:
			if msg["userName"] == self.config.user.username:
				if int(msg["id"]) not in [tp_id for tp_id, ds_id in self.deletionQueue]:
					messages.append(msg) # this is a message from an other bot, not this instance
			else:
				messages.append(msg)

		self.lastId = lastId

		# split between deletions and actual messages
		msgs = messages
		deletions, messages = [], []
		[(deletions if m['content'].startswith('/delete') else messages).append(m) for m in msgs]

		for deletion in deletions:
			await self.deleteDiscordMessage(bot, deletion['content'].strip().split(' ')[-1])

		for message in messages:
			message['avatar'] = f"https://tiplanet.org/forum/avatar.php?id={message['userId']}"
			if int(message["userId"]) in self.config.bots: # if it's a bot we parse content for the user who post
				content = message["content"]
				match = re.match(r"^\[b]\[color=(#?\w+)]\[url=(?P<urlinfo>.+?)](?P<name>.+?)\[\/url]\[\/color]\[\/b]: ", content)
				urlinfo = match.group("urlinfo")
				# urlinfo might contain more than the avatar in the future?
				message['avatar'] = f'https://cdn.discordapp.com/{urlinfo}'
				message["content"] = content[len(match.group()):]
				message["userName"] = match.group("name")

			await self.postDiscordMessage(message, bot)

	async def deleteDiscordMessage(self, bot, id):
		try:
			candidates = [ds_id for tp_id, ds_id in self.deletionQueue if tp_id == int(id)]
			if len(candidates) == 0:
				return

			ds_id = candidates[0]
			channel = await bot.fetch_channel(self.fullconfig.SHOUTBOX.channel)

			await channel.delete_messages([Object(ds_id)])
		finally:
			pass

	async def postDiscordMessage(self, message, bot):
		if (message["content"].split(' ')[0] in ['/login', '/logout']) and self.config.sendConnections:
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
		if msg is None: return

		self.connectionMsg = None

		ds_msg = self.webhook.send(
			msg,
			wait=True, # so we can get the ds_msg
			avatar_url=message['avatar'],
			username=f'{self.fullconfig.DEVPREFIX}{message["userName"]}{roleSuffix}',
			allowed_mentions=AllowedMentions(everyone=False, users=[await bot.fetch_user(self.config.notif[user]) for user in self.config.notif], roles=False, replied_user=False)
		)

		if ds_msg is not None:
			self.deletionQueue[self.deletionQueueIndex] = (int(message["id"]), ds_msg.id)
			self.deletionQueueIndex = (self.deletionQueueIndex + 1) % len(self.deletionQueue)

	def postChatMessage(self, message, channel="Public"):
		payload = {
			"channelName": channel,
			"text": message
		}

		chat = self.session.post(self.getUrl(self.config.chat), data=payload, timeout=self.HTTP_TIMEOUT)
		return self.publicMessages(self.parseChatResponse(chat))[-1]["id"]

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
			requests.packages.urllib3.disable_warnings(requests.packages.urllib3.exceptions.InsecureRequestWarning)
			self.lastId = 0
			return

		try:
			with open(os.path.join(os.path.dirname(__file__), '../lastId.json')) as file:
				file = json.load(file)

				if file["lastId"]:
					self.lastId = file["lastId"]
				else:
					self.lastId = None
		except:
			self.lastId = None
			pass

	def writeLastIdFile(self):
		with open(os.path.join(os.path.dirname(__file__), '../lastId.json'), "w") as file:
			file.write(json.dumps({ "lastId": self.lastId }))
