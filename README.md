<h1 align="center">Welcome to ShoutBot 👋</h1>
<p align="center">
  <img alt="Version" src="https://img.shields.io/badge/version-0.1.0-blue.svg?cacheSeconds=2592000" />
  <a href="/license" target="_blank">
    <img alt="License: GPL--3.0" src="https://img.shields.io/badge/License-GPL--3.0-yellow.svg" />
  </a>
</p>

This project is a bridge between TI-Planet shoutbox and Discord

## Contribute: 

If you find a bug, or want some feature you can open an [issue](https://github.com/LeGmask/ShoutBot/issues/new/choose). Otherwise you could create a pull request, and if the pull request is good we can think about merging it.

## Setup:

### Requirements

Use Python 3.13 or 3.14 and Poetry 2.5.2. The [Docker image](#docker) uses Python 3.13.

### Install

Initialize the parser submodule and install the locked dependencies from the checkout. Use `python3.14` in the environment command if that is your installed version.

```sh
git submodule update --init --recursive
poetry env use python3.13
poetry sync
```

### Config

For setting up the bot, you need :

-   A Discord bot with **Message Content Intent** enabled under **Bot → Privileged Gateway Intents** in the Discord Developer Portal
-   A TI-Planet account
-   A webhook in your shoutbox Discord channel

The defaults are in `config.json`. Copy `config_override.json.default` to `config_override.json` before entering your credentials.

Enter the Discord bot token, webhook ID and token, and TI-Planet account credentials in `config_override.json`. Values in this file override `config.json`.

### Usage

To run the server, run in your terminal :

```sh
poetry run python main.py
```

### Docker

Build from the checkout after initializing the submodule and creating `config_override.json`. Create the state file before starting Compose so Docker can mount it as a file.

```sh
touch lastId.json
docker compose up --build -d
```

Use `docker compose logs -f bot` to follow the bridge logs.

## Licence

This program is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version.
See [license](license) for details.
