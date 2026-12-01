This settings page allows you to manage your download indexers. Aside from the standard options, there are options that are specific to certain types of indexers. These are listed below.

## GetComics

### Avoid Large Downloads

GetComics offers downloads directly from their servers, but throttles the download speed significantly after downloading the first 400MB of a file. If the file is smaller than 400MB, then the download speed is never throttled. When this option is enabled, then if a file is larger than 400MB, try all external services (like Mega, MediaFire, etc.) first before resorting to downloading directly from the servers of GetComics.

### Service Preference

GetComics not only offers downloads directly from their servers, but also via services like Mega and MediaFire. When a download on GetComics is found and has multiple possible download services, this defines which service takes priority. If the first download fails, Kapowarr will try the next service in order.

If you have an account for one of these services (see [Credentials](./downloadclients.md#credentials) setting), you might want to put that one at the top, to make Kapowarr take advantage of the extra features that the account offers (extra bandwidth, higher rate limit, etc.).  

## Newznab (Usenet)

Kapowarr can search usenet indexers that offer a Newznab API. This includes most usenet indexers (NZBGeek, DrunkenSlug, etc.) and indexer managers like NZBHydra2 and Prowlarr. Multiple Newznab indexers can be added. Downloads found on a Newznab indexer are sent to a [usenet client](./downloadclients.md#usenet-clients), so at least one needs to be added.

### URL

The base URL of the indexer's API, e.g. `https://api.nzbgeek.info` or `http://192.168.2.15:5076` for NZBHydra2. Kapowarr adds `/api` itself if it's not included already.

### API Key

The API key of your account at the indexer (or the API key of NZBHydra2/Prowlarr).

### Categories

The Newznab categories to search in, separated by commas. Leave empty to use the standard comics category (`7030`). Some indexers put comics in a different or custom category; check the indexer's website for the category IDs it uses (e.g. `7030,7000`). Releases that are not in one of these categories will not be found.

### API limits

Most usenet indexers limit how many API calls (searches and NZB downloads) can be made per day. To use as few as possible, Kapowarr searches for a volume as a whole first. If more than 5 issues are still missing afterwards, it does not search for them one by one.

### Problems

When searching on an indexer fails (e.g. the API key is wrong, the API limit is reached or the indexer is down), the indexer is marked with ⚠ on this page. Open it to see what went wrong. The mark disappears once a search succeeds again.
