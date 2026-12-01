<p align="center">
    <img src="./frontend/static/img/favicon.svg" alt="Kapowarr" style="margin: 20px 0; width: 15rem;">
</p>
<p align="center">
    <a href="https://hub.docker.com/r/mrcas/kapowarr"><img src="https://img.shields.io/docker/pulls/mrcas/kapowarr?color=blue"></a>
    <a href="https://github.com/Casvt/Kapowarr"><img src="https://img.shields.io/github/stars/Casvt/Kapowarr?style=flat&color=blue"></a>
    <a href="https://ko-fi.com/casvt"><img src="https://img.shields.io/badge/Donate-Ko--Fi-blue"></a>
    <a href="https://github.com/Casvt/Kapowarr/blob/main/LICENSE"><img src="https://img.shields.io/github/license/Casvt/Kapowarr?color=blue"></a>
</p>

# Kapowarr

Kapowarr is a software to build and manage a comic book library, fitting in the *arr suite of software.

Kapowarr allows you to build a digital library of comics. You can add volumes, map them to a folder and start managing! Download, rename, move and convert issues of the volume (including TPBs, One Shots, Hard Covers, and more). The whole process is automated and can be customised in the settings.

Featured on [Noted](https://noted.lol/kapowarr/).

## Features

- Run a "Search Monitored" to download whole volumes with one click
- Or use "Manual Search" to decide yourself what to download
- Import your existing library right into Kapowarr
- Support for all major operating systems
- Download using DDL, Pixeldrain, Mega and many other services
- Downloaded files automatically get moved wherever you want and renamed in the format you desire
- Archive files can be extracted and their contents renamed after downloading or with a single click
- The recognisable UI from the *arr suite of software

## Installation, support and documentation

- For instructions on how to install Kapowarr, see the [installation documentation](https://casvt.github.io/Kapowarr/installation/installation/)
- For support, a [Discord server](https://discord.gg/5gWtW3ekgZ) and [subreddit](https://www.reddit.com/r/kapowarr/) are available, or [make an issue](https://github.com/Casvt/Kapowarr/issues)
- For the planning of features or their progress, check the [project board](https://github.com/users/Casvt/projects/5)
- For all documentation, see the [documentation hub](https://casvt.github.io/Kapowarr/)
- For donations, go to the [Ko-Fi page](https://ko-fi.com/casvt)

## Screenshots

![](https://github.com/user-attachments/assets/04656209-288e-4263-a2df-93e06758c443)
![](https://github.com/user-attachments/assets/3fa8177c-f016-4cbd-b73e-6b577840b08e)
![](https://github.com/user-attachments/assets/69d59c21-3983-4acc-8777-ae0c7b65fdff)
![](https://github.com/user-attachments/assets/6e26c4e9-3c75-4b2c-b853-9fe2b56c9617)


## Changelog

Changes of this fork (Kapowarr with usenet support) compared to upstream Kapowarr v1.3.2. Also available in [CHANGELOG.md](CHANGELOG.md).

### Unreleased

#### Added

- **Usenet support.**
    - **Newznab indexers** (Settings > Indexers > Usenet): works with most usenet indexers (NZBGeek, DrunkenSlug, etc.) and with NZBHydra2 and Prowlarr. Multiple indexers can be added.
    - **NZBGet** (v18+) and **SABnzbd** (v3+) as download clients (Settings > Download Clients > Usenet Clients).
    - Kapowarr downloads the NZB file itself and sends it to the client, so the client doesn't need access to the indexer. Finished downloads are imported, renamed and matched like torrents.
    - Issues are searched both as `001` and `1`, as most usenet releases use zero-padded issue numbers.
    - After a restart, Kapowarr picks up downloads that are already in the client instead of grabbing them again.
- **Newznab categories**: choose which categories to search per indexer (default: `7030`, Comics).
- **Download client category and priority** for NZBGet and SABnzbd (default category: `kapowarr`).
- **Indexer problems are shown** on the Indexers page: an indexer whose last search failed is marked with ⚠ and the reason (wrong API key, API limit reached, connection failed). The mark disappears when a search succeeds again.
- **Concurrent usenet/torrent downloads** setting (Settings > Download): how many usenet/torrent downloads are sent to the download client at once. The rest waits in the queue of Kapowarr. `0` means unlimited (the default, and the previous behaviour).
- **Concurrent direct downloads** can now be set to `0` for unlimited.
- **Unraid template** (`unraid/kapowarr-with-nzb.xml`), running as `99:100` with a single `/data` folder for comics and downloads so that imports are instant moves.
- **Docker image build**: a GitHub Actions workflow publishes the image to `ghcr.io/dr1zak/kapowarr-with-nzb` on every push to `main` and for version tags.
- A clear error when downloading a usenet release while no usenet client is set up.

#### Changed

- **Fewer indexer API calls**: usenet indexers don't search for issues one by one when more than 5 issues are still missing after the volume search. A volume search typically costs 2 API calls instead of over 10.
- **RSS sync on Newznab fetches more pages when needed**, so releases are no longer missed when more than 100 are posted between two syncs. A quiet sync still costs one API call.
- **Volume covers are only re-downloaded** when the issues of the volume changed or every 30 days, instead of every cover every day. A failed cover download no longer removes the existing cover.
- NZBGet's download history is only fetched once a download has left NZBGet's queue, instead of every 30 seconds.
- RSS sync matches releases to volumes much faster (about 3 seconds to 0.02 seconds for 2,000 volumes and 300 releases).
- The library list is loaded with one query for all volumes instead of separate counts per volume.
- Database writes no longer wait for the disk on every commit (`synchronous = NORMAL`, safe with the write-ahead log), and there's a new index on `volume_files.volume_id`.
- Direct downloads send at most two progress updates per second, and the shown speed is averaged over that time.

#### Fixed

- **Only the first indexer was used for searching** when more than one indexer was set up; the others were skipped.
- **Searching crashed** when two indexers finished searching in the same round.
- **Downloads could get stuck in the queue**: when multiple downloads of the same download client (qBittorrent, Transmission, NZBGet, SABnzbd) were active, updating their status could crash a download thread.
- A download could be started twice when multiple downloads finished at the same moment.
- The test button when adding an indexer showed an error message even when the test succeeded.

#### Upgrade notes

- The database is migrated automatically on startup (to version 54).
- On Unraid, map the same host folder to `/data` in Kapowarr and in your download client (NZBGet, SABnzbd, qBittorrent), and add `/data/comics` as root folder in Kapowarr. See the Docker installation docs.
- For NZBGet, keep the `AppendNzbDir` option enabled (the default). Kapowarr only imports from a folder that belongs to a single download.
- After the first image build, set the package on GitHub (`kapowarr-with-nzb` under Packages) to public, so Unraid can pull it without logging in.
