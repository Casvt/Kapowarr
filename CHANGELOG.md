# Changelog

All notable changes of this fork (Kapowarr with usenet support) compared to
upstream Kapowarr v1.3.2.

## Unreleased

### Added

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

### Changed

- **Fewer indexer API calls**: usenet indexers don't search for issues one by one when more than 5 issues are still missing after the volume search. A volume search typically costs 2 API calls instead of over 10.
- **RSS sync on Newznab fetches more pages when needed**, so releases are no longer missed when more than 100 are posted between two syncs. A quiet sync still costs one API call.
- **Volume covers are only re-downloaded** when the issues of the volume changed or every 30 days, instead of every cover every day. A failed cover download no longer removes the existing cover.
- NZBGet's download history is only fetched once a download has left NZBGet's queue, instead of every 30 seconds.
- RSS sync matches releases to volumes much faster (about 3 seconds to 0.02 seconds for 2,000 volumes and 300 releases).
- The library list is loaded with one query for all volumes instead of separate counts per volume.
- Database writes no longer wait for the disk on every commit (`synchronous = NORMAL`, safe with the write-ahead log), and there's a new index on `volume_files.volume_id`.
- Direct downloads send at most two progress updates per second, and the shown speed is averaged over that time.

### Fixed

- **Only the first indexer was used for searching** when more than one indexer was set up; the others were skipped.
- **Searching crashed** when two indexers finished searching in the same round.
- **Downloads could get stuck in the queue**: when multiple downloads of the same download client (qBittorrent, Transmission, NZBGet, SABnzbd) were active, updating their status could crash a download thread.
- A download could be started twice when multiple downloads finished at the same moment.
- The test button when adding an indexer showed an error message even when the test succeeded.

### Upgrade notes

- The database is migrated automatically on startup (to version 54).
- On Unraid, map the same host folder to `/data` in Kapowarr and in your download client (NZBGet, SABnzbd, qBittorrent), and add `/data/comics` as root folder in Kapowarr. See the Docker installation docs.
- For NZBGet, keep the `AppendNzbDir` option enabled (the default). Kapowarr only imports from a folder that belongs to a single download.
- After the first image build, set the package on GitHub (`kapowarr-with-nzb` under Packages) to public, so Unraid can pull it without logging in.
