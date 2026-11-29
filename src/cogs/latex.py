import io
import re
from urllib.parse import quote

import aiohttp
from discord import File
from discord.ext import commands

from ..parser import discord_message_content


class Latex(commands.Cog):
	# Google retired the Chart API TeX renderer; CodeCogs serves the same kind of PNG.
	RENDER_URL = "https://latex.codecogs.com/png.image?"
	# Keep the white-on-dark look of the previous renderer.
	PREAMBLE = r"\dpi{150}\bg{black}\color{white}"
	MAX_FORMULAS = 5
	TIMEOUT = aiohttp.ClientTimeout(total=15)

	def __init__(self, bot, config):
		self.bot = bot
		self.config = config.DISCORD.cogs.latex
		self.webhook_id = config.TIPLANET.webhook.id
		# Formulas are sent to a third-party renderer, so only handle the channels chosen for it.
		self.channels = {int(channel) for channel in self.config.channels or [config.SHOUTBOX.channel]}

	async def render(self, session, formula):
		async with session.get(self.RENDER_URL + quote(self.PREAMBLE + formula)) as response:
			response.raise_for_status()
			if not response.content_type.startswith("image/"):
				raise ValueError(f"Unexpected LaTeX renderer response ({response.content_type})")
			return await response.read()

	@commands.Cog.listener()
	async def on_message(self, message):
		if message.author == self.bot.user or message.channel.id not in self.channels:
			return

		content = discord_message_content(message, self.webhook_id)
		formulas = [formula.strip() for formula in re.findall(r"\$\$([\s\S]*?)\$\$", content)]
		formulas = [formula for formula in formulas if formula][:self.MAX_FORMULAS]
		if not formulas:
			return

		await message.add_reaction("🔍")
		try:
			async with message.channel.typing():
				async with aiohttp.ClientSession(timeout=self.TIMEOUT) as session:
					images = [await self.render(session, formula) for formula in formulas]
				files = [File(io.BytesIO(image), filename=f"latex-{index}.png") for index, image in enumerate(images)]
				await message.reply(files=files, mention_author=False)
			await message.remove_reaction("🔍", self.bot.user)
			await message.add_reaction("✅")
		except Exception:
			await message.add_reaction("❌")
