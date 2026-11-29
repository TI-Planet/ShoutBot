#!/usr/bin/env python3

import asyncio
import logging

from discord.ext import commands

from src.bonfire import bonfire
from src.cog import Cog
from src.config import config
from src.tiplanet import tiplanet


__version__ = "under developpement"

bot = commands.Bot(command_prefix=config.PREFIX)
chat = tiplanet(config)
cogs = Cog(config, bot, chat)
discord = bonfire(config, bot, chat, cogs)
logger = logging.getLogger(__name__)
poll_task = None


async def poll_chat():
	while not bot.is_closed():
		await bot.wait_until_ready()
		try:
			chat.refreshLogin()
			await chat.updateChat(bot)
		except Exception as error:
			logger.warning("Chat poll failed (%s)", type(error).__name__)
		await asyncio.sleep(config.TIPLANET.pollingInterval)


@bot.event
async def on_ready():
	global poll_task
	print(f"Bot {bot.user.name} connected on {len(bot.guilds)} server{'s'*(len(bot.guilds)>1)}")
	if poll_task is None or poll_task.done():
		poll_task = asyncio.create_task(poll_chat())


@bot.event
async def on_message(message):
	await discord.updateChat(message)
	await bot.process_commands(message)


@bot.event
async def on_raw_message_delete(event):
	discord.deleteChat(event)


try:
	bot.run(config.DISCORD.token)
finally:
	try:
		chat.logout()
	except Exception as error:
		logger.warning("Chat logout failed (%s)", type(error).__name__)
	print('EXITING')
