from .parser import Parser, discord_message_content
import asyncio
import logging
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from discord import MessageReferenceType


logger = logging.getLogger(__name__)


class bonfire:
	def __init__(self, config, bot, chat, cogs):
		self.config = config
		self.chat = chat
		self.bot = bot
		self.parser = Parser(self.config)
		self.commands = cogs.getCommands()

	async def updateChat(self, message):
		if message.author == self.bot.user or str(message.webhook_id) == str(self.config.TIPLANET.webhook.id):
			return

		if message.content in self.commands:
			return

		if (message.channel.id == self.config.SHOUTBOX.channel):
			try:
				track = not self.config.TIPLANET.selfBot or not message.content.startswith('/')
				# Handlers reach the lock in Discord arrival order, and asyncio.Lock wakes waiters in order.
				# Holding it until the mapping is stored keeps the poller from relaying this post back.
				async with self.chat.lock:
					text = self.generateMessage(message)
					chat_id = await asyncio.to_thread(self.chat.postChatMessage, text, track=track)
					if chat_id is not None:
						self.chat.rememberMessage(chat_id, message.id, "discord")
						self.chat.writeLastIdFile()
						self.chat.connectionMsg = None
			except Exception as error:
				logger.warning("Could not confirm the AJAXChat post (%s)", type(error).__name__)
				try:
					await message.add_reaction('❌')
				except Exception:
					pass
				return

			# temporarily add a reaction in case of success
			if self.config.DISCORD.messageCheckMarkDuration:
				async def removeReaction():
					await asyncio.sleep(self.config.DISCORD.messageCheckMarkDuration)
					await message.remove_reaction('✅', self.bot.user)
				await message.add_reaction('✅')
				asyncio.ensure_future(removeReaction())


	def generateMessage(self, message):
		quotePrefix = ''
		attachmentSuffix = ''

		# A reply may refer to a deleted message or one outside the Discord cache.
		reference = getattr(message.reference, "resolved", None)
		parent_id = self.getForumReplyID(message)
		if parent_id is None and getattr(reference, "author", None) is not None:
			author = self.getName(reference.author)

			quote = discord_message_content(reference, self.config.TIPLANET.webhook.id, clean=True)
			quote = self.parser.remove_quotes(quote)
			quote = self.parser.parse_markdown2bbcode(quote)

			quotePrefix = f'[quote={author}]{quote}[/quote] '

		# this contains files
		if (message.attachments is not None and len(message.attachments) != 0):
			attachmentSuffix = '\n'.join([self.attachmentToString(a) for a in message.attachments])
			attachmentSuffix = f'\n{attachmentSuffix}'

		name = f"{self.config.DEVPREFIX}{self.getName(message.author)}"
		name = f"{name}{' ☎️' if str(message.webhook_id) == str(self.config.TIPLANET.irc.id) else ''}"
		avatar = message.author.display_avatar.url.removeprefix("https://cdn.discordapp.com/")
		name = f"[url={avatar}]{name}[/url]"
		name = f"[b][color={self.getColor(message.author)}]{name}[/color][/b]: "

		msg = self.parser.parse_markdown2bbcode(message.clean_content)

		reply_prefix = f"[reply={parent_id}] " if parent_id is not None else ""
		return f"{reply_prefix}{name if not self.config.TIPLANET.selfBot else ''}{quotePrefix}{msg}{attachmentSuffix}"

	def getForumReplyID(self, message):
		reference = message.reference
		if getattr(reference, "type", None) != MessageReferenceType.default:
			return None
		if reference.channel_id != message.channel.id or (self.config.TIPLANET.selfBot and message.content.startswith('/')):
			return None
		return next((chat_id for chat_id, discord_id, _ in reversed(self.chat.deletionQueue)
			if discord_id == reference.message_id), None)

	def getColor(self, author):
		try:
			roleIds = [int(role.id) for role in author.roles]
			for roleId, value in self.config.DISCORD.roles.items():
				if int(roleId) in roleIds:
					return value.split('//')[0].strip()
		except:
			pass
		return 'block'

	def getName(self, user):
		return user.display_name if self.config.DISCORD.useDisplayName else user.name

	IMAGE_EXTENSIONS = ('png', 'jpg', 'jpeg', 'gif', 'bmp', 'webp')

	def attachmentToString(self, attachment):
		# Attachment URLs carry signed query parameters (ex, is, hm) that must be kept.
		path = urlsplit(attachment.url).path
		extension = path.rsplit('.', 1)[-1].lower() if '.' in path.rsplit('/', 1)[-1] else ''
		is_image = (attachment.content_type or '').startswith('image/') or extension in self.IMAGE_EXTENSIONS

		if attachment.width and attachment.height and is_image:
			width, height = self.thumbnailDimensions(attachment.width, attachment.height)
			thumbnail = self.withQuery(attachment.proxy_url, width=width, height=height)
			ret = f'[url={attachment.url}][img]{thumbnail}[/img][/url]'
		else:
			basename = attachment.filename or unquote(path.rsplit('/', 1)[-1])
			ret = f'[url={attachment.url}]{basename}[/url]'

		if attachment.is_spoiler():
			ret = f'[ispoiler]{ret}[/ispoiler]'

		return ret

	@staticmethod
	def withQuery(url, **params):
		parts = urlsplit(url)
		query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key not in params]
		query += [(key, str(value)) for key, value in params.items()]
		return urlunsplit(parts._replace(query=urlencode(query)))

	def thumbnailDimensions(self, width, height):
		max_w = self.config.TIPLANET.thumbnails.maxWidth
		max_h = self.config.TIPLANET.thumbnails.maxHeight
		computed_w = width * max_h/height
		computed_h = height * max_w/width
		if max_w * computed_h < computed_w * max_h:
			return (int(max_w), int(computed_h))
		else:
			return (int(computed_w), int(max_h))

	async def deleteChat(self, event):
		if event.channel_id != self.config.SHOUTBOX.channel:
			return
		async with self.chat.lock:
			for chat_id, discord_id, source in self.chat.deletionQueue:
				if discord_id == event.message_id and source == "discord":
					await asyncio.to_thread(self.chat.deleteChatMessage, chat_id)
					return
