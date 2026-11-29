import asyncio

import discord
from discord.ext import commands


class Chat(commands.Cog):
	def __init__(self, bot, config, chat):
		self.bot = bot
		self.config = config
		self.chat = chat
		self.embed = {}

	@commands.command(name="online")
	async def _online(self, message):
		async with self.chat.lock:
			users = await asyncio.to_thread(self.chat.getOnline)
		messageContent = ""

		for user in users:
			messageContent += f"{user['username']}{' 📱' if user['mobile'] else ''} \n"
		embed=discord.Embed(title="Utilisateurs en ligne", url="https://tiplanet.org/forum/chat", description=f"```{messageContent}```", color=0x00ff00)
		embed.set_thumbnail(url="https://tiplanet.org/forum/styles/prosilver/theme/images/tiplanet_header_logo.png")
		reply = await message.reply(embed=embed, mention_author=False)

		await reply.add_reaction("🗑️")
		# Only the member who asked for the list may delete it.
		self.embed[reply.id] = message.author.id

		# After 60 seconds, it deletes it from the storage dictionary
		await asyncio.sleep(60)
		self.embed.pop(reply.id, None)

	@commands.Cog.listener()
	async def on_raw_reaction_add(self, reaction):
		# The user cache is not filled without the members intent, so use the event payload.
		if reaction.user_id == self.bot.user.id or (reaction.member is not None and reaction.member.bot):
			return
		if reaction.emoji.name != "🗑️" or self.embed.get(reaction.message_id) != reaction.user_id:
			return

		channel = self.bot.get_channel(reaction.channel_id) or await self.bot.fetch_channel(reaction.channel_id)
		try:
			await channel.get_partial_message(reaction.message_id).delete()
		except discord.NotFound:
			pass
		self.embed.pop(reaction.message_id, None)
