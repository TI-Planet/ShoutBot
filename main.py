#!/usr/bin/env python3

import asyncio
import logging

import discord
from discord.ext import commands

from src.bonfire import bonfire
from src.cog import Cog
from src.config import config
from src.reactions import ReactionBridge
from src.tiplanet import tiplanet


logger = logging.getLogger(__name__)


class ShoutBot(commands.Bot):
	def __init__(self, config, chat):
		intents = discord.Intents.default()
		intents.message_content = True
		super().__init__(command_prefix=config.PREFIX, intents=intents)
		self.config = config
		self.chat = chat
		self.bridge_cogs = Cog(config, self, chat)
		self.relay = bonfire(config, self, chat, self.bridge_cogs)
		self.reactions = ReactionBridge(self, chat)
		self.poll_task = None

	async def setup_hook(self):
		await self.bridge_cogs.loadCogs()

	async def poll_chat(self):
		while not self.is_closed():
			await self.wait_until_ready()
			try:
				async with self.chat.lock:
					await asyncio.to_thread(self.chat.refreshLogin)
					await self.chat.updateChat(self)
					await self.reactions.update()
			except Exception as error:
				logger.warning("Chat poll failed (%s)", type(error).__name__)
			await asyncio.sleep(self.config.TIPLANET.pollingInterval)

	async def on_ready(self):
		print(f"Bot {self.user.name} connected on {len(self.guilds)} server{'s' if len(self.guilds) != 1 else ''}")
		if self.poll_task is None or self.poll_task.done():
			self.poll_task = asyncio.create_task(self.poll_chat())

	async def on_message(self, message):
		await self.relay.updateChat(message)
		await self.process_commands(message)

	async def on_raw_message_delete(self, event):
		await self.relay.deleteChat(event)

	async def on_raw_reaction_add(self, event):
		self.reactions.receive(event, removing=False)

	async def on_raw_reaction_remove(self, event):
		self.reactions.receive(event, removing=True)


def main():
	chat = tiplanet(config)
	try:
		ShoutBot(config, chat).run(config.DISCORD.token)
	finally:
		try:
			chat.logout()
		except Exception as error:
			logger.warning("Chat logout failed (%s)", type(error).__name__)
		print("EXITING")


if __name__ == "__main__":
	main()
