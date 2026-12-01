## Built-in Clients

A list of the download clients Kapowarr has built-in. It uses these to download from multiple download services used by GetComics. Clicking on one of them shows a window with more information and, if the client has support for it, an option to enter credentials (see below).

### Credentials

If you have an account with Mega or Pixeldrain, Kapowarr has the ability to use this account. If you provide your login credentials for the service, Kapowarr will then take advantage of the extra features that your account has access to (higher speeds and limits, usually). You can enter the credentials by clicking on the client and filling in the form.

## Torrent Clients

By adding at least one torrent client, Kapowarr is able to download torrents.

!!! warning "Using localhost in combination with a Docker container"
    If the torrent or usenet client is hosted on the host OS, and Kapowarr is running inside a Docker container, then it is not possible to use `localhost` in the base URL of the torrent client. Instead, the IP address used by the host OS must be used.

## Usenet Clients

By adding at least one usenet client, Kapowarr is able to download NZB files found on [Newznab indexers](./indexers.md#newznab-usenet). The following clients are supported:

- **NZBGet** (v18 or newer): enter the base URL (e.g. `http://192.168.2.15:6789`) and the username and password set in NZBGet under `Settings > Security` (`ControlUsername` and `ControlPassword`).
- **SABnzbd** (v3 or newer): enter the base URL (e.g. `http://192.168.2.15:8080`) and, as the API Token, the API key found in SABnzbd under `Config > General > Security`.

Kapowarr downloads the NZB file from the indexer itself and sends it to the client. Once the client has finished downloading, repairing and unpacking, Kapowarr imports the files from the folder that the client reports.

### Category

The category to add downloads to in the client. Leave empty to use `kapowarr`. A category with this name does not have to exist in the client, but creating one allows you to give Kapowarr downloads their own download folder.

### Priority

The priority with which downloads are added to the client: Low, Normal (default), High or Force (download even when the client is paused).

!!! warning "Every download needs its own folder"
    Kapowarr removes the download folder after importing, so it only imports from a folder that belongs to that download alone. For NZBGet, the option `AppendNzbDir` (`Settings > Paths`) must be enabled (which it is by default). SABnzbd always does this.

!!! tip "Docker"
    When the usenet client and Kapowarr run in different Docker containers, make sure that Kapowarr has access to the folder the client downloads to (e.g. mount the same host folder in both containers). If the folder is mounted at different paths in the two containers, add a [remote path mapping](#remote-path-mappings) for the client.

## Remote Path Mappings

When a remote download client and Kapowarr do not run on the same machine (because at least one of them is on another machine or in a Docker container), then filepaths could not match up. For example, a torrent client might be running in a Docker container where the download folder is at `/downloads` which maps to `/home/media/downloads` on the host while Kapowarr is running on the host. Then when Kapowarr reaches out to the torrent client, it'll report that the file is located at `/downloads/file.ext`. But Kapowarr can actually find it at `/home/media/downloads/file.ext`. 'Remote Path Mappings' allows you to add such a mapping so that Kapowarr can translate filepaths that are reported by the external download client to where it can actually find it.

When adding a remote mapping, choose the client it's for and then set the paths. The remote path is the path that the client reports (e.g. `/downloads`). The local path is the path that Kapowarr should actually look (e.g. `/home/media/downloads`).

!!! warning "Cross-OS remote mapping"
    Kapowarr currently does not support remote mappings between different operating systems. So for example, if a client is running on Windows and Kapowarr on Linux, then it currently doesn't support translating those. 
