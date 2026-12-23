<p align="center">
    <img src="./frontend/static/img/favicon.svg" alt="Kapowarr" width="160">
</p>

# Kapowarr

Kapowarr organizes a digital comic library. It matches your files to [Comic Vine](https://comicvine.gamespot.com/), renames and files them into folders, shows which issues you're missing, and can download them.

This is a fork of [Casvt/Kapowarr](https://github.com/Casvt/Kapowarr) with a redesigned interface, an import inbox that reads ComicTagger tags, simpler automatic downloads, and a self-contained Mac app.

<picture>
    <source media="(prefers-color-scheme: dark)" srcset="./docs/screenshots/library-dark.webp">
    <img src="./docs/screenshots/library-light.webp" alt="The library page, showing series covers with a publisher filter and the number of issues that have files">
</picture>

## What it does

**Import files you already have.** Kapowarr scans your root folders for comics that aren't in the library. Files tagged with a Comic Vine ID, for example by [ComicTagger](https://github.com/llithium/comictagger), are matched by that ID. The rest are matched by title. You check the guesses and fix the misses in one inbox before any file moves.

![The import inbox, with a guessed match open for review and the folder its files will go to](./docs/screenshots/import.webp)

**Organize the library.** Browse by publisher, search as you type, and filter to missing issues. Select one series or several to change their edition, folder or files together. File and folder names follow formats you set.

**Convert archives.** Convert between CBZ, CBR, ZIP and RAR, or extract archives to folders.

**Download issues.** Search [GetComics](https://getcomics.org/) for one issue or everything a series is missing, then let Kapowarr choose or pick a link yourself. It downloads directly or through Mega, MediaFire, WeTransfer, Pixeldrain, qBittorrent or Transmission. If a direct download fails, it tries another mirror.

Each series has one **Automatic downloads** setting: off, new issues only, missing and new issues, or only the issues you pick.

![A series page, with its issue list and the automatic downloads setting](./docs/screenshots/series.webp)

### Two settings worth knowing

- **Settings → General → Organizer only** hides everything about downloading, for people who only use Kapowarr to import and organize files.
- **Settings → Downloads → When a download finishes** can put new files in a folder to tag first, instead of moving them straight into the library.

## Install

### Mac app

The app needs an Apple Silicon Mac with macOS 15 or newer. It includes Python and UnRAR.

1. Download the DMG from the [latest release](https://github.com/llithium/Kapowarr/releases/latest), or [build it yourself](#build-the-mac-app-yourself).
2. Drag **Kapowarr** to **Applications** and open it. Your browser opens the interface, and an icon in the menu bar lets you reopen or quit it.

The app isn't notarized by Apple, so macOS may block a downloaded copy the first time. Allow it under **System Settings → Privacy & Security → Open Anyway**. Your library data is kept in `~/Library/Application Support/Kapowarr`, so replacing the app doesn't touch it. See [the Mac app guide](docs/src/installation/macos_app.md) for updates, logs and signing.

### Docker

This fork doesn't publish an image, so Docker builds one from your checkout. Upstream's `mrcas/kapowarr` image doesn't include this fork's changes.

```sh
git clone https://github.com/llithium/Kapowarr.git
cd Kapowarr
# Set your download and comics folders in docker-compose.yml, then:
docker compose up -d --build
```

Open <http://localhost:5656>.

### From source

Use Python 3.8 or newer on macOS, Linux or Windows.

```sh
git clone https://github.com/llithium/Kapowarr.git
cd Kapowarr
python3 -m venv .venv
source .venv/bin/activate   # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python Kapowarr.py
```

Open <http://localhost:5656>. Run `python Kapowarr.py --help` for the port, database and log folder options.

## First run

1. In **Settings → General**, add a [Comic Vine API key](https://comicvine.gamespot.com/api/). It's free, and Kapowarr needs it to look up comics.
2. In **Settings → Media management**, add a root folder. This is where your series folders live.
3. Use **Import files** for comics you already have, or **Add comics** to start with a series.

## Build the Mac app yourself

You need an Apple Silicon Mac, Apple's Command Line Tools (`xcode-select --install`) and Python 3.12 or newer (`brew install python`).

```sh
git clone https://github.com/llithium/Kapowarr.git
cd Kapowarr
./build.sh            # builds dist/Kapowarr.app
./build.sh install    # also copies it to /Applications
```

Quit Kapowarr before you install over it. An app you built yourself opens without the Privacy & Security step, but macOS may ask again for access to your folders after a rebuild.

To update later, run `git pull` and `./build.sh install` in the same folder. To make a DMG, see [the Mac app guide](docs/src/installation/macos_app.md#build-locally).

## Development

[CONTRIBUTING.md](CONTRIBUTING.md) covers the development setup and [the interface notes](docs/UI.md) cover the frontend, which has no build step. Run the tests with:

```sh
python -m unittest discover -s tests -p '*.py'
node --test tests/frontend/frontend.test.cjs
```

## Upstream

Kapowarr is made by [Casvt](https://github.com/Casvt). The [upstream documentation](https://casvt.github.io/Kapowarr/) explains the features both versions share, though its screenshots, menus and Docker image are the original's. If you like Kapowarr, you can [support Casvt on Ko-fi](https://ko-fi.com/casvt).

Please don't report problems with this fork to the upstream project or its Discord.

Licensed under the [GNU GPL v3](LICENSE).
