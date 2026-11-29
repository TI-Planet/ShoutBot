import asyncio
import logging
import unicodedata

import discord


logger = logging.getLogger(__name__)


class ReactionBridge:
	def __init__(self, bot, chat):
		self.bot = bot
		self.chat = chat
		self.pending = {}
		self.blocked = set()
		self.custom_emoji = {}
		for code, value in chat.config.emojis.items():
			emoji = discord.PartialEmoji.from_str(value)
			if emoji.id is not None:
				self.custom_emoji.setdefault(emoji.id, code)

	def to_discord(self, value):
		mapped = self.chat.config.emojis.get(value)
		if mapped:
			return mapped
		first = ord(value[0]) if value else 0
		if first and (unicodedata.category(value[0]) == 'So' or
			0x2194 <= first <= 0x21FF or 0x2600 <= first <= 0x27FF or
			0x2B00 <= first <= 0x2BFF or value.endswith('\u20e3')):
			return value
		return None

	def receive(self, event, removing):
		if event.channel_id != self.bot.config.SHOUTBOX.channel or event.user_id == self.bot.user.id:
			return
		emoji = event.emoji
		value = self.custom_emoji.get(emoji.id) if emoji.id is not None else emoji.name
		if not value:
			return
		member = event.member or self.bot.get_user(event.user_id)
		if member and member.bot:
			return
		name = member.display_name if member else 'Discord'
		key = (event.message_id, event.user_id, value)
		self.pending[key] = (removing, name)

	async def send_pending(self, mapping):
		for key, operation in list(self.pending.items()):
			message_id, user_id, value = key
			chat_id = mapping.get(message_id)
			removing, name = operation
			if chat_id is not None:
				existing = [row_id for row_id, row in self.chat.reactionRows.items()
					if row == (chat_id, value, str(user_id))]
				if removing:
					for row_id in existing:
						await asyncio.to_thread(self.chat.deleteChatMessage, row_id)
				elif not existing:
					await asyncio.to_thread(self.chat.postReaction, chat_id, value, str(user_id), name)
			if self.pending.get(key) is operation:
				self.pending.pop(key)

	async def update(self):
		# The caller holds the same lock that covers message polling and ID mapping.
		mapping = {discord_id: chat_id for chat_id, discord_id, _ in self.chat.deletionQueue}
		await self.send_pending(mapping)
		target_ids = set(mapping.values())
		desired = set()
		for target_id, value, actor in self.chat.reactionRows.values():
			if target_id in target_ids and actor is None:
				emoji = self.to_discord(value)
				if emoji:
					desired.add((target_id, emoji))

		mirrored = self.chat.mirroredReactions
		previous = mirrored.copy()
		mirrored.intersection_update(item for item in previous if item[0] in target_ids)
		self.blocked.intersection_update(desired)
		try:
			added = desired - mirrored - self.blocked
			removed = mirrored - desired
			if not added and not removed:
				return
			channel_id = self.bot.config.SHOUTBOX.channel
			channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
			discord_ids = {chat_id: discord_id for discord_id, chat_id in mapping.items()}
			for item in sorted(added):
				chat_id, emoji = item
				message = channel.get_partial_message(discord_ids[chat_id])
				try:
					await message.add_reaction(discord.PartialEmoji.from_str(emoji))
				except discord.HTTPException as error:
					if error.status not in {400, 403, 404}:
						raise
					self.blocked.add(item)
					logger.warning('Could not add a Discord reaction (%s)', error.status)
				else:
					mirrored.add(item)
			for item in sorted(removed):
				chat_id, emoji = item
				message = channel.get_partial_message(discord_ids[chat_id])
				try:
					await message.remove_reaction(discord.PartialEmoji.from_str(emoji), self.bot.user)
				except discord.NotFound:
					pass
				mirrored.discard(item)
		finally:
			if mirrored != previous:
				self.chat.writeLastIdFile()
