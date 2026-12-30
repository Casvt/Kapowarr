# -*- coding: utf-8 -*-

"""
Generic functions and classes
"""

from __future__ import annotations

from asyncio import sleep
from base64 import urlsafe_b64encode
from datetime import datetime
from functools import lru_cache
from hashlib import pbkdf2_hmac
from multiprocessing.pool import Pool
from os import cpu_count, environ, sep
from os.path import basename, dirname, exists, isfile, join
from re import compile
from subprocess import run
from sys import base_exec_prefix, executable, maxsize, platform, version_info
from threading import current_thread
from typing import (TYPE_CHECKING, Any, Callable, Collection, Dict, Iterable,
                    Iterator, List, Mapping, Sequence, Tuple, Union)
from unicodedata import normalize
from urllib.parse import quote_plus, unquote, unquote_plus, urlencode, urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout
from bencoding import bdecode
from cron_converter import Cron
from requests import RequestException, Session as RSession
from requests.adapters import HTTPAdapter, Retry
from urllib3 import __version__ as urllib3_version

from backend.base.custom_exceptions import ClientNotWorking, CredentialInvalid
from backend.base.definitions import (RAR_EXECUTABLES, BrokenClientReason,
                                      Constants, OSType, ProxyType, T, U)
from backend.base.logging import LOGGER, get_log_filepath

if TYPE_CHECKING:
    from multiprocessing import SimpleQueue
    from multiprocessing.pool import IMapIterator
    from subprocess import CompletedProcess

    from flask.ctx import AppContext


# region System
@lru_cache(1)
def get_os_type() -> OSType:
    """Determine what the OS of the system is.

    Returns:
        OSType: The determined OS.
    """
    if platform.startswith("linux"):
        return OSType.LINUX

    elif platform.startswith("win"):
        return OSType.WINDOWS

    elif platform == "darwin":
        return OSType.MACOS

    return OSType.OTHER


def can_run_64bit_executable() -> bool:
    """Determine whether an external 64bit executable can be run.

    Returns:
        bool: Whether a 64bit executable can be run.
    """
    # Python must be 64-bit
    if maxsize <= 2**32:
        return False

    # Windows-specific OS check
    if get_os_type() == OSType.WINDOWS:
        return "PROGRAMFILES(X86)" in environ

    # Linux + macOS + Other
    return True


def current_thread_id() -> int:
    """Get the ID of the current thread.

    Returns:
        int: The ID.
    """
    return current_thread().native_id or -1


def get_python_version() -> str:
    """Get python version as string. E.g. `"3.8.10.final.0"`

    Returns:
        str: The python version.
    """
    return ".".join(
        str(i) for i in list(version_info)
    )


def check_min_python_version(
    min_major: int,
    min_minor: int,
    min_micro: int
) -> bool:
    """Check whether the version of Python that is used is equal or higher than
    the version given. Will log a critical error if not.

    ```
    # On Python3.9.1
    >>> check_min_python_version(3, 8, 2)
    True
    >>> check_min_python_version(3, 10, 0)
    False
    ```

    Args:
        min_major (int): The minimum major version.
        min_minor (int): The minimum minor version.
        min_micro (int): The miminum micro version.

    Returns:
        bool: Whether it's equal or higher than the version given or below it.
    """
    min_version = (
        min_major,
        min_minor,
        min_micro
    )
    current_version = (
        version_info.major,
        version_info.minor,
        version_info.micro
    )

    if current_version < min_version:
        LOGGER.critical(
            "The minimum python version required is python"
            + ".".join(map(str, min_version))
            + " (currently " + ".".join(map(str, current_version)) + ")."
        )
        return False

    return True


def get_python_exe() -> Union[str, None]:
    """Get the absolute filepath to the python executable.

    Returns:
        Union[str, None]: The python executable path, or `None` if not found.
    """
    filepath = executable or None

    if get_os_type() == OSType.MACOS and not isfile(filepath or ''):
        bundle_path = join(
            base_exec_prefix,
            "Resources",
            "Python.app",
            "Contents",
            "MacOS",
            "Python"
        )
        if exists(bundle_path):
            from os import symlink
            from tempfile import mkdtemp
            filepath = join(mkdtemp(), "python")
            symlink(bundle_path, filepath)

    if filepath and not isfile(filepath):
        filepath = None

    return filepath


def get_version_from_pyproject(filepath: str) -> str:
    """Get the application version from the `pyproject.toml` file.

    Args:
        filepath (str): The path to the `pyproject.toml` file.

    Raises:
        RuntimeError: Version not found in file.

    Returns:
        str: The version string.
    """
    with open(filepath, "r") as f:
        for line in f:
            if line.startswith("version = "):
                version = line.split('"')[1]
                if version[0].isdecimal():
                    version = "V" + version
                return version
        else:
            raise RuntimeError("Version not found in pyproject.toml")


def run_rar(args: List[str]) -> CompletedProcess[str]:
    """Run rar executable. Platform is taken care of inside function.

    Args:
        args (List[str]): The arguments to give to the executable.

    Raises:
        KeyError: Platform not supported.

    Returns:
        CompletedProcess[str]: The result of the process.
    """
    from backend.base.files import folder_path

    exe = folder_path('backend', 'lib', RAR_EXECUTABLES[get_os_type()])
    return run([exe, *args], capture_output=True, text=True)


# region Helpers
def check_filter(element: T, element_filter: Collection[T]) -> bool:
    """Check if `element` is in `element_filter`, but only if `element_filter`
    has content, otherwise return True. Useful for filtering where an empty
    filter is possible.

    ```
    >>> check_filter(2, [1, 2, 3])
    True
    >>> check_filter(4, [1, 2, 3])
    False
    >>> check_filter(2, [])
    True
    ```

    Args:
        element (T): The element to check for.
        element_filter (Collection[T]): The filter.
            If empty, True is returned.

    Returns:
        bool: Whether the element is in the filter if the filter has
            content, otherwise True.
    """
    return True if not element_filter else (element in element_filter)


def filtered_iter(
    elements: Iterable[T],
    element_filter: Collection[T]
) -> Iterator[T]:
    """Yields elements from `elements` but an element is only yielded if
    `element_filter` is empty or if the element is in `element_filter`. Useful
    for applying the filter `element_filter` to elements where an empty filter
    is possible.

    ```
    >>> list(filtered_iter([1, 2, 3, 4], [2, 4, 5]))
    [2, 4]
    >>> list(filtered_iter([1, 2, 3, 4], []))
    [1, 2, 3, 4]
    ```

    Args:
        elements (Iterable[T]): The elements to iterate over and yield.
        element_filter (Collection[T]): The filter. If empty, all elements of
            `elements` are returned.

    Yields:
        Iterator[T]: All elements in `elements` if `element_filter` is
            empty, otherwise only elements that are in `element_filter`.
    """
    if not element_filter:
        yield from elements
        return

    else:
        for el in elements:
            if el in element_filter:
                yield el
        return


def hash_credential(salt: bytes, credential: str) -> str:
    """Hash a credential, like a password or username.

    Args:
        salt (bytes): The salt to use with the hash.
        credential (str): The data to hash.

    Returns:
        str: The resulting hash.
    """
    return urlsafe_b64encode(
        pbkdf2_hmac("sha256", credential.encode(), salt, 100_000)
    ).decode()


def get_torrent_info(torrent: bytes) -> Dict[bytes, Any]:
    """Get the info from the contents of a torrent file.

    Args:
        torrent (bytes): The contents of a torrent file.

    Returns:
        Dict[bytes, Any]: The info.
    """
    return bdecode(torrent)[b"info"] # type: ignore


def build_magnet_link(hash: str, name: Union[bytes, str]) -> str:
    """Build a magnet link based on a hash and filename. Trackers are
    automatically added.

    Args:
        hash (str): The hash of the torrent.
        name (Union[bytes, str]): The filename of the torrent.

    Returns:
        str: The resulting magnet link.
    """
    if isinstance(name, bytes):
        name = name.decode('utf-8')

    params = [
        ('xt', f'urn:btih:{hash}'),
        ('dn', name),
        ('tr', 'udp://tracker.cyberia.is:6969/announce'),
        ('tr', 'udp://tracker.port443.xyz:6969/announce'),
        ('tr', 'http://tracker3.itzmx.com:6961/announce'),
        ('tr', 'udp://tracker.moeking.me:6969/announce'),
        ('tr', 'http://vps02.net.orel.ru:80/announce'),
        ('tr', 'http://tracker.openzim.org:80/announce'),
        ('tr', 'udp://tracker.skynetcloud.tk:6969/announce'),
        ('tr', 'https://1.tracker.eu.org:443/announce'),
        ('tr', 'https://3.tracker.eu.org:443/announce'),
        ('tr', 'http://re-tracker.uz:80/announce'),
        ('tr', 'https://tracker.parrotsec.org:443/announce'),
        ('tr', 'udp://explodie.org:6969/announce'),
        ('tr', 'udp://tracker.filemail.com:6969/announce'),
        ('tr', 'udp://tracker.nyaa.uk:6969/announce'),
        ('tr', 'udp://retracker.netbynet.ru:2710/announce'),
        ('tr', 'http://tracker.gbitt.info:80/announce'),
        ('tr', 'http://tracker2.dler.org:80/announce')
    ]

    return "magnet:?" + urlencode(params)


def get_schedules_next_run(cron_schedule: str) -> int:
    """Return the next run timestamp from a cron schedule string.

    Args:
        cron_schedule (str): The cron schedule.

    Returns:
        int: The epoch timestamp of the next run.
    """
    return round(
        Cron(cron_schedule).schedule(datetime.now()).next().timestamp()
    )


def return_api(
    result: Any,
    error: Union[str, None] = None,
    code: int = 200
) -> Tuple[Dict[str, Any], int]:
    """Format API response data.

    Args:
        result (Any): The response data.
        error (Union[str, None], optional): The name of the error, if any.
            Defaults to None.
        code (int, optional): The HTTP response code. Defaults to 200.

    Returns:
        Tuple[Dict[str, Any], int]: Flask route response formatted data.
    """
    return {'error': error, 'result': result}, code


# region Sequences
def batched(l: Sequence[T], n: int) -> Iterator[Sequence[T]]:
    """Iterate over `l` in batches.

    ```
    >>> list(batched([1, 2, 3, 4, 5, 6, 7], 2))
    [[1, 2], [3, 4], [5, 6], [7]]
    ```

    Args:
        l (Sequence[T]): The sequence to iterate over.
        n (int): The batch size.

    Yields:
        Iterator[Sequence[T]]: A batch of size `n` from `l`.
    """
    for ndx in range(0, len(l), n):
        yield l[ndx: ndx + n]


def first_of_range(
    n: Union[T, Tuple[T, ...], List[T]]
) -> T:
    """Get the first element from a variable that could potentially be a range,
    but could also be a single value. In the case of a single value, the value
    is returned.

    ```
    >>> first_of_range([1, 2])
    1
    >>> first_of_range(1)
    1
    ```

    Args:
        n (Union[T, Tuple[T, ...], List[T]]): The range or single value.

    Returns:
        T: The first element or single value.
    """
    if isinstance(n, (Tuple, List)):
        return n[0]
    else:
        return n


def first_of_subarrays(
    subarrays: Iterable[Sequence[T]]
) -> List[T]:
    """Get the first element of each sub-array.

    ```
    >>> first_of_subarrays([[1, 2], [3, 4]])
    [1, 3]
    ```

    Args:
        subarrays (Iterable[Sequence[T]]): List of sub-arrays.

    Returns:
        List[T]: List with first value of each sub-array.
    """
    return [e[0] for e in subarrays]


def force_range(
    n: Union[T, Tuple[T, ...], List[T]]
) -> Sequence[T]:
    """Create range if input isn't already.

    ```
    >>> force_range(1)
    (1, 1)
    >>> force_range([1, 2])
    [1, 2]
    ```

    Args:
        n (Union[T, Tuple[T, ...], List[T]]): The value or range.

    Returns:
        Sequence[T]: The range.
    """
    if isinstance(n, (Tuple, List)):
        return n
    else:
        return (n, n)


# region Strings
def force_prefix(source: str, prefix: str = sep) -> str:
    """Add `prefix` to the start of `source`,
    but only if it's not already there.

    ```
    >>> force_prefix('example.com', 'http://')
    'http://example.com'
    >>> force_prefix('http://example.com', 'http://')
    'http://example.com'
    ```

    Args:
        source (str): The string to process.
        prefix (str, optional): The prefix to apply.
            Defaults to `os.sep`.

    Returns:
        str: The resulting string with prefix applied.
    """
    if source.startswith(prefix):
        return source
    else:
        return prefix + source


def force_suffix(source: str, suffix: str = sep) -> str:
    """Add `suffix` to `source`, but only if it's not already there.

    ```
    >>> force_suffix('/path/to/folder')
    '/path/to/folder/'
    >>> force_suffix('example.com/index.html', '.html')
    'example.com/index.html'
    ```

    Args:
        source (str): The string to process.
        suffix (str, optional): The suffix to apply.
            Defaults to `os.sep`.

    Returns:
        str: The resulting string with suffix applied.
    """
    if source.endswith(suffix):
        return source
    else:
        return source + suffix


def extract_year_from_date(
    date: Union[str, None],
    default: T = None
) -> Union[int, T]:
    """Get the year from a date in the format `YYYY-MM-DD`.

    Args:
        date (Union[str, None]): The date.
        default (T, optional): Value if year can't be extracted.
            Defaults to None.

    Returns:
        Union[int, T]: The year or the default value.
    """
    if date:
        try:
            return int(date.split('-')[0])
        except ValueError:
            return default
    else:
        return default


# region Sanitation
def normalize_string(s: str) -> str:
    """Decode percentage-encoded strings, replace encoding errors (`_28` -> `(`),
    replace common unicode with ascii equivalents (`’` -> `'`), strip leading
    and trainling whitespace, and remove double spaces.

    Args:
        s (str): Input string.

    Returns:
        str: Normalised string.
    """
    s = (unquote(s)
        .replace('_28', '(')
        .replace('_29', ')')
        .replace('–', '-')
        .replace('—', '-')
        .replace('’', "'")
        .replace('‘', '\'')
        .replace('`', '\'')
        .replace('“', '"')
        .replace('”', '"')
    )
    s = " ".join(s.strip().split())
    return s


combining_marks_regex = compile(r'[\u0300-\u036f]')
remove_illegal_chars = compile(
    r'(<|>|(?<!^\w):|\"|\||\?|\*|\x00|(?:\s|\.)+(?=$|\\|/))'
)
compact_illegal_chars = compile(
    r'(\b[<>:]\b)'
)
spaced_illegal_chars = compile(
    r'(\b\s[<>]\s\b|\b:\s\b)'
)
compact_illegal_sep = compile(
    r'((?:\b|^)/(?:\b|$))'
)


def strongly_normalize_string(s: str) -> str:
    """On top of the standard normalisation of `normalize_string()`, also
    replace special characters with their ascii version (`æ` to `ae`), NFKD
    normalise unicode (`ō` to `o`), remove accents (`é` to `e`) and remove
    non-ascii characters.

    Args:
        s (str): Input string.

    Returns:
        str: Normalised string.
    """
    s = (normalize_string(s)
        .replace('æ', 'ae')
        .replace('Æ', 'AE')
        .replace('œ', 'oe')
        .replace('Œ', 'OE')
        .replace('ß', 'ss')
        .replace('ø', 'o')
        .replace('Ø', 'O')
    )
    s = normalize('NFKD', s)
    s = combining_marks_regex.sub('', s)
    s = s.encode("ascii", "ignore").decode("ascii")
    s = " ".join(s.strip().split())
    return s


def sanitize_filename(filename: str, replace_illegal: bool) -> str:
    """Clean a filename by normalizing it, and removing illegal characters or
    replacing them smartly.

    ```
    >>> sanitize_filename("Batman/Bruce: Joker>Riddler... ", False)
    'BatmanBruce JokerRiddler'
    >>> sanitize_filename("Batman/Bruce: Joker>Riddler... ", True)
    'Batman-Bruce - Joker-Riddler'
    ```

    Args:
        filename (str): The string to clean.
        replace_illegal (bool): Instead of simply removing all illegal
            characters, potentially replace them with a dash.

    Returns:
        str: The cleaned string.
    """
    normalized = normalize_string(filename)

    if replace_illegal:
        no_compact_sep = compact_illegal_sep.sub('-', normalized)
        no_spaced_sep = no_compact_sep.replace(' / ', ' - ')
        no_compact_illegal = compact_illegal_chars.sub('-', no_spaced_sep)
        illegal_replaced = spaced_illegal_chars.sub(' - ', no_compact_illegal)
    else:
        illegal_replaced = normalized.replace('/', '').replace('\\', '')

    no_illegal_chars = remove_illegal_chars.sub('', illegal_replaced)
    no_double_spaces = " ".join(no_illegal_chars.strip().split())
    return no_double_spaces


def sanitize_filepath(filepath: str, replace_illegal: bool) -> str:
    """Clean every part of a filepath using `sanitize_filename()`.

    Args:
        filepath (str): The filepath to clean.
        replace_illegal (bool): Instead of simply removing all illegal
            characters, potentially replace them with a dash.

    Returns:
        str: The cleaned filepath.
    """
    normalized = normalize_string(filepath)
    parts = normalized.split(sep)
    sanitized_parts = [
        sanitize_filename(part, replace_illegal)
        for part in parts
    ]
    joined_filepath = sep.join(sanitized_parts)
    return joined_filepath


def normalize_number(s: str) -> str:
    """Turn user-entered numbers (in string form) into more handable versions.
    Handles locale, unknown numbers, trailing chars, surrounding whitespace,
    etc.

    Args:
        s (str): Input string representing a(n) (issue) number.

    Returns:
        str: Normalised string.
    """
    return (s
        .replace(',', '.')
        .replace('?', '0')
        .rstrip('.')
        .strip()
        .lower()
    )


def normalize_year(s: str) -> Union[int, None]:
    """Turn user-entered years (in string form) into an int if possible.
    Handles unknown numbers, trailing chars, surrounding whitespace,
    etc.

    Args:
        s (str): Input string representing a year.

    Returns:
        Union[int, None]: The year, or None if it failed to convert the string.
    """
    if not s:
        return None

    s = (s
        .strip()
        .lower()
        .replace('circa ', '')
        .replace('-', '0')
        .replace(',', '/')
        .replace('?', '')
        .replace('>', '')
        .replace('<', '')
        .replace('+', '')
        .replace('.', '')
    )

    if '/' in s:
        for date_part in s.split('/'):
            if len(date_part) == 4:
                s = date_part
                break
        else:
            return None

    if s and s.isdigit():
        return int(s)
    return None


SCALE_SIZES = {
    'b': 1,
    'kb': 1000,
    'mb': 1000000,
    'gb': 1000000000,
    'tb': 1000000000000
}


def normalize_size(s: str) -> int:
    """Turn a user-entered file size string into an integer for byte size.

    Args:
        s (str): The string containing the file size (e.g. "200 MB").

    Returns:
        int: The number of bytes that the file size is.
    """
    # We remove the i from 'GiB' as it's not
    # agreed upon which one means what anyway
    s = s.lower().replace('i', '').strip()
    for unit, size in SCALE_SIZES.items():
        if not s.endswith(unit):
            continue

        n = s.replace(unit, "").strip()
        try:
            return int(float(n) * size)
        except ValueError:
            continue

    return 0


def normalize_base_url(base_url: str) -> str:
    """Turn a user-entered base URL into a standard format. No trailing slash,
    URL parameters or fragments, and `http://` prefix applied if no protocol is
    found.

    Args:
        base_url (str): Input base URL.

    Returns:
        str: Normalised base URL.
    """
    result = base_url.split("#")[0].split("?")[0].rstrip('/')
    if not result.startswith(("http://", "https://")):
        result = f"http://{result}"
    return result


def normalize_download_link_to_filename(
    link: str,
    replace_illegal: bool
) -> str:
    """Extract a sanitised filename from a URL or a response header value.

    Args:
        link (str): The link or header value.
            E.g. `https://example.com/dl/file.ext` or the filename extracted
            from the Content-Disposition header value.
        replace_illegal (bool): Instead of simply removing all illegal
            characters, potentially replace them with a dash.

    Returns:
        str: The filename.
    """
    link = unquote_plus(link)
    path = urlsplit(link).path
    filename = path.split("/")[-1].split("\\")[-1]
    return sanitize_filename(filename, replace_illegal)


# region Numbers
def to_number_cv_id(ids: Iterable[Union[str, int]]) -> List[int]:
    """Convert CV IDs into numbers.

    Args:
        ids (Iterable[Union[str, int]]): CV IDs. Can have any common format,
            like `123`, `"123"`, `"4050-123"`, `"cv:123"` and `"cv:4050-123"`.

    Raises:
        ValueError: Invalid CV ID.

    Returns:
        List[int]: The converted CV IDs, in format `NNNN`.
    """
    result: List[int] = []
    for i in ids:
        if isinstance(i, int):
            result.append(i)
            continue

        if i.startswith("cv:"):
            i = i.partition(':')[2]

        if i.isdigit():
            result.append(int(i))

        elif i.startswith("4050-") and i.replace('-', '').isdigit():
            result.append(int(i.split("4050-")[-1]))

        else:
            raise ValueError(f"Unable to convert {i} to a CV ID number")

    return result


def to_string_cv_id(ids: Iterable[Union[str, int]]) -> List[str]:
    """Convert CV IDs into short strings.

    Args:
        ids (Iterable[Union[str, int]]): CV IDs. Can have any common format,
            like `123`, `"123"`, `"4050-123"`, `"cv:123"` and `"cv:4050-123"`.

    Raises:
        ValueError: Invalid CV ID.

    Returns:
        List[str]: The converted CV IDs, in format `"NNNN"`.
    """
    return [str(i) for i in to_number_cv_id(ids)]


def to_full_string_cv_id(ids: Iterable[Union[str, int]]) -> List[str]:
    """Convert CV IDs into long strings.

    Args:
        ids (Iterable[Union[str, int]]): CV IDs. Can have any common format,
            like `123`, `"123"`, `"4050-123"`, `"cv:123"` and `"cv:4050-123"`.

    Raises:
        ValueError: Invalid CV ID.

    Returns:
        List[str]: The converted CV IDs, in format `"4050-NNNN"`.
    """
    return ["4050-" + str(i) for i in to_number_cv_id(ids)]


def check_overlapping_issues(
    issues_1: Union[float, Tuple[float, float]],
    issues_2: Union[float, Tuple[float, float]]
) -> bool:
    """Check if two issues overlap. Both can be single issues or ranges.

    ```
    >>> check_overlapping_issues((1.5, 3.0), (3.1, 5.0))
    False
    >>> check_overlapping_issues((1.0, 3.0), (2.0, 4.0))
    True
    >>> check_overlapping_issues(3.0, (3.0, 4.0))
    True
    ```

    Args:
        issues_1 (Union[float, Tuple[float, float]]): First issue (range).
        issues_2 (Union[float, Tuple[float, float]]): Second issue (range).

    Returns:
        bool: Whether they overlap.
    """
    if isinstance(issues_1, (float, int)):
        if isinstance(issues_2, (float, int)):
            return issues_1 == issues_2
        else:
            return issues_2[0] <= issues_1 <= issues_2[1]
    else:
        if isinstance(issues_2, (float, int)):
            return issues_1[0] <= issues_2 <= issues_1[1]
        else:
            return (issues_1[0] <= issues_2[0] <= issues_1[1]
                or issues_1[0] <= issues_2[1] <= issues_1[1])


def check_overlapping_pos(
    established_positions: Sequence[Tuple[int, int]],
    check_positions: Tuple[int, int]
) -> bool:
    """Check whether a position range overlaps with existing position ranges.

    Args:
        established_positions (Sequence[Tuple[int, int]]): The existing position
            ranges.
        check_positions (Tuple[int, int]): The position range to check.

    Returns:
        bool: Whether they overlap.
    """
    return any(
        e_pos[0] <= check_positions[0] < e_pos[1]
        or e_pos[0] < check_positions[1] <= e_pos[1]
        for e_pos in established_positions
    )


def fix_year(year: int) -> int:
    """Fix year numbers that are probably a typo.

    ```
    >>> fix_year(1890)
    1980
    >>> fix_year(2010)
    2010
    >>> fix_year(2204)
    2024
    ```

    Args:
        year (int): The possibly broken year.

    Returns:
        int: The fixed year or input year if not broken.
    """
    if 1900 <= year < 2100:
        return year

    year_str = list(str(year))

    if len(year_str) == 3:
        year_str.insert(1, '0')

    if year_str[0] in ('8', '9') and year_str[1] == '1':
        year_str[0], year_str[1] = year_str[1], year_str[0]

    result = int(''.join(year_str))
    if 1900 <= result < 2100:
        return result

    return int(year_str[0] + year_str[2] + year_str[1] + year_str[3])


# region Helper Classes
class Singleton(type):
    """
    Make each initialisation of a class return the same instance by setting
    this as the metaclass. Works across threads, but not spawned subprocesses.
    """

    _instances = {}

    def __call__(cls, *args, **kwargs):
        c_term = cls.__module__ + '.' + cls.__name__

        if c_term not in cls._instances:
            cls._instances[c_term] = super().__call__(*args, **kwargs)

        return cls._instances[c_term]


class CommaList(list):
    """
    Normal list but init can _also_ take a string with comma seperated values.
    Using str() will convert it back to a string with comma seperated values.

    ```
    >>> c = CommaList('blue,green,red')
    >>> c.append('purple')
    >>> str(c)
    'blue,green,red,purple'
    ```
    """

    def __init__(self, value: Union[str, Iterable[str]]):
        """Create an instance.

        Args:
            value (Union[str, Iterable[str]]): Either a string of comma-seperated
            values, or any other standard input to the `list` class.
        """
        if not isinstance(value, str):
            super().__init__(value)
            return

        if not value:
            super().__init__([])
        else:
            super().__init__(value.split(','))
        return

    def __str__(self) -> str:
        return ','.join(self)


class DictKeyedDict(dict):
    """
    Normal dict but key is dict.
    """

    def __convert_dict(self, key: Mapping) -> str:
        converted_key = ','.join(
            sorted(key.keys()) + sorted(map(str, key.values()))
        )
        return converted_key

    def __getitem__(self, key: Mapping) -> Any:
        return super().__getitem__(
            self.__convert_dict(key)
        )[1]

    def get(self, key: Mapping, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default

    def __setitem__(self, key: Mapping, value: Any) -> None:
        return super().__setitem__(
            self.__convert_dict(key),
            (key, value)
        )

    def setdefault(self, key: Mapping, default: Any = None) -> Any:
        if key not in self:
            self[key] = default

        return self[key]

    def __contains__(self, key: object) -> bool:
        if not isinstance(key, Mapping):
            return False

        return super().__contains__(
            self.__convert_dict(key)
        )

    def keys(self) -> Iterator[Any]: # type: ignore
        return (v[0] for v in super().values())

    def values(self) -> Iterator[Any]: # type: ignore
        return (v[1] for v in super().values())

    def items(self) -> Iterator[Tuple[Any, Any]]: # type: ignore
        return zip(self.keys(), self.values())


class DateFormatter:
    """When inserting/formatting a date into a string (f-string or str.format()),
    insert this class that receives the date instead to allow the date to be
    formatted using strf formats.

    ```
    >>> df = DateFormatter("2026-02-03")
    >>> f"Date: {df:%B %Y}"
    'Date: February 2026'
    ```
    """

    def __init__(self, date: str) -> None:
        """Initialise the date formatter.

        Args:
            date (str): The date, in YYYY-MM-DD format.
        """
        self.date = date
        self.date_obj = datetime.strptime(date, "%Y-%m-%d")
        return

    def __str__(self) -> str:
        return self.date

    def __format__(self, format_spec: str) -> str:
        if not format_spec:
            return self.date

        try:
            return self.date_obj.strftime(format_spec)
        except (ValueError, TypeError):
            # Invalid spec
            return self.date


# region Requests
@lru_cache(1)
def _running_urllib3_v2_and_above() -> bool:
    """Detect whether urllib3 version v2.0.0+ is used or not.

    Returns:
        bool: True if v2.0.0+ is used.
    """
    major_version = int(urllib3_version.lower().lstrip('v').split('.')[0])
    return major_version >= 2


def init_urllib_retry(
    total: int,
    method_whitelist: Collection[str],
    status_forcelist: Collection[int],
    backoff_factor: int
) -> Retry:
    """Create a urllib3 Retry object that is compatible with both
    urllib3 v1 and v2.

    Args:
        total (int): Total number of retries to allow.
        method_whitelist (Collection[str]): HTTP methods to retry on.
        status_forcelist (Collection[int]): HTTP status codes to force a retry.
        backoff_factor (int): The backoff factor to apply between attempts.

    Returns:
        Retry: A Retry object that can be used with requests.
    """
    if _running_urllib3_v2_and_above():
        return Retry(
            total=total,
            allowed_methods=frozenset(method_whitelist), # type: ignore
            status_forcelist=status_forcelist,
            backoff_factor=backoff_factor
        )
    else:
        return Retry(
            total=total,
            method_whitelist=frozenset(method_whitelist), # type: ignore
            status_forcelist=status_forcelist,
            backoff_factor=backoff_factor
        )


class Session(RSession):
    """
    Inherits from `requests.Session`. Adds retries, sets user agent and handles
    CloudFlare blockages using FlareSolverr.

    Either returns response as expected, raises `requests.exceptions.RetryError`
    or any other `requests.exceptions.RequestException`.
    """

    def __init__(
        self,
        retry: bool = True,
        root_url_to_fs: bool = False
    ) -> None:
        from backend.implementations.flaresolverr import FlareSolverr

        super().__init__()

        self.fs = FlareSolverr(root_url_to_fs)

        if retry:
            retries = init_urllib_retry(
                total=Constants.TOTAL_RETRIES,
                method_whitelist=[],
                status_forcelist=Constants.STATUS_FORCELIST_RETRIES,
                backoff_factor=Constants.BACKOFF_FACTOR_RETRIES
            )
            self.mount("http://", HTTPAdapter(max_retries=retries))
            self.mount("https://", HTTPAdapter(max_retries=retries))

        self.headers.update({"User-Agent": Constants.DEFAULT_USERAGENT})

        return

    def request( # type: ignore
        self,
        method: str,
        url: str,
        params: Union[Dict[str, Any], None] = None,
        data: Union[list, dict, None] = None,
        headers: Union[Dict[str, str], None] = None,
        cookies=None, files=None, auth=None,
        timeout: Union[int, None] = Constants.REQUEST_TIMEOUT,
        allow_redirects=True,
        proxies=None, hooks=None,
        stream=None, verify=None,
        cert=None, json=None
    ):
        ua, cf_cookie = self.fs.get_ua_cookies(url)
        self.headers.update({"User-Agent": ua})
        self.cookies.update({"cf_clearance": cf_cookie})

        result = super().request(
            method, url, params, data, headers,
            cookies, files, auth,
            timeout, allow_redirects,
            proxies, hooks,
            stream, verify,
            cert, json
        )

        if (
            self.fs.is_cf_challenge(result.status_code, result.headers)
            and self.fs.handle_cf_block(result.url)
        ):
            challenged_url = result.url
            ua, clearance = self.fs.get_ua_cookies(challenged_url)
            result = super().request(
                method, challenged_url, None, data,
                {**(headers or {}), "User-Agent": ua},
                {"cf_clearance": clearance}, files, auth,
                timeout, allow_redirects,
                proxies, hooks,
                stream, verify,
                cert, json
            )

        if 400 <= result.status_code < 500:
            LOGGER.warning(
                "%s request to %s returned with code %d",
                result.request.method,
                result.request.url,
                result.status_code
            )
            LOGGER.debug(
                "Request response for %s %s: %s",
                result.request.method,
                result.request.url,
                result.text
            )

        return result


class AsyncSession(ClientSession):
    """
    Inherits from `aiohttp.ClientSession`. Adds retries, sets user agent and
    handles CloudFlare blockages using FlareSolverr.

    Either returns response as expected or raises
    `aiohttp.client_exceptions.ClientError`.
    """

    def __init__(
        self,
        retry: bool = True,
        root_url_to_fs: bool = False
    ) -> None:
        from backend.implementations.flaresolverr import FlareSolverr

        super().__init__(
            headers={"User-Agent": Constants.DEFAULT_USERAGENT},
            timeout=ClientTimeout(
                connect=Constants.REQUEST_TIMEOUT,
                sock_read=Constants.REQUEST_TIMEOUT
            ),
            trust_env=True
        )

        self.retry = retry
        self.fs = FlareSolverr(root_url_to_fs)

        return

    async def _request(self, *args, **kwargs):
        method, url = args[0], args[1]
        sleep_time = Constants.BACKOFF_FACTOR_RETRIES
        total_retries = Constants.TOTAL_RETRIES if self.retry else 1

        ua, cf_cookie = self.fs.get_ua_cookies(url)
        self.headers.update({"User-Agent": ua})
        self.cookie_jar.update_cookies({"cf_clearance": cf_cookie})

        for round in range(1, total_retries + 1):
            try:
                result = await super()._request(*args, **kwargs)
                LOGGER.debug(
                    'Made async request: %s "%s" %d %d',
                    method, result.url,
                    result.status,
                    int(result.headers.get('Content-Length', -1))
                )

                if (
                    self.retry
                    and result.status in Constants.STATUS_FORCELIST_RETRIES
                ):
                    raise ClientError

            except ClientError:
                if round == total_retries:
                    # Exhausted retries
                    raise

                LOGGER.warning(
                    "%s request failed for url %s. Retrying for round %d...",
                    method, url, round + 1
                )

                await sleep(sleep_time)
                sleep_time = (
                    Constants.BACKOFF_FACTOR_RETRIES *
                    (2 ** (round - 1))
                )
                continue

            if (
                self.fs.is_cf_challenge(result.status, result.headers)
                and await self.fs.handle_cf_block_async(str(result.url))
            ):
                challenged_url = str(result.url)
                ua, clearance = self.fs.get_ua_cookies(challenged_url)
                result.release()
                result = await super()._request(
                    method, challenged_url,
                    **{
                        **kwargs,
                        "params": None,
                        "headers": {
                            **(kwargs.get("headers") or {}),
                            "User-Agent": ua
                        },
                        "cookies": {"cf_clearance": clearance}
                    }
                )

            if 400 <= result.status < 500:
                LOGGER.warning(
                    "%s request to %s returned with code %d",
                    method, url, result.status
                )
                LOGGER.debug(
                    "Request response for %s %s: %s",
                    method, url, await result.text()
                )

            return result

        raise ClientError

    async def __aenter__(self):
        return self

    async def get_text(
        self,
        url: str,
        params: Dict[str, Any] = {},
        headers: Dict[str, Any] = {},
        quiet_fail: bool = False
    ) -> str:
        """Fetch a page and return the body.

        Args:
            url (str): The URL to fetch from.

            params (Dict[str, Any], optional): Any additional params.
                Defaults to {}.

            headers (Dict[str, Any], optional): Any additional headers.
                Defaults to {}.

            quiet_fail (bool, optional): If True, don't raise an exception
                if the request fails. Return an empty string instead.
                Defaults to False.

        Raises:
            ClientError: Request failed and quiet_fail is False.

        Returns:
            str: The body of the response.
        """
        try:
            async with self.get(url, params=params, headers=headers) as response:
                return await response.text()

        except ClientError:
            if quiet_fail:
                return ''
            raise

    async def get_content(
        self,
        url: str,
        params: Dict[str, Any] = {},
        headers: Dict[str, Any] = {},
        quiet_fail: bool = False
    ) -> bytes:
        """Fetch a page and return the content in bytes.

        Args:
            url (str): The URL to fetch from.

            params (Dict[str, Any], optional): Any additional params.
                Defaults to {}.

            headers (Dict[str, Any], optional): Any additional headers.
                Defaults to {}.

            quiet_fail (bool, optional): If True, don't raise an exception
                if the request fails. Return an empty bytestring instead.
                Defaults to False.

        Raises:
            ClientError: Request failed and quiet_fail is False.

        Returns:
            bytes: The content of the response.
        """
        try:
            async with self.get(url, params=params, headers=headers) as response:
                return await response.content.read()

        except ClientError:
            if quiet_fail:
                return b''
            raise


# region Proxy
def build_proxy_url(
    protocol: ProxyType,
    host: str,
    port: int,
    username: str,
    password: str
) -> Union[str, None]:
    """Create a URL to the proxy based on the input variables.

    Args:
        protocol (ProxyType): The type of protocol used to contact the proxy.
            If its `ProxyType.NONE`, then the proxy is disabled so `None` is
            returned.
        host (str): The domain name or IP-address of the proxy.
        port (int): The port to contact the proxy at.
        username (str): The username to authorise the access to the proxy. Leave
            as an empty string to disable authentication.
        password (str): The password to authorise the access to the proxy. Leave
            as an empty string to disable authentication.

    Note:
        Either supply both the username or password, or none. If not both are
            supplied, then the URL is created without the credentials.

    Returns:
        Union[str, None]: Either the proxy URL, or `None` if the proxy is
            disabled based on whether the protocol is set to `ProxyType.NONE`.
    """
    if protocol == ProxyType.NONE:
        return None

    proxy_url = f"{protocol.value}://"
    if username and password:
        proxy_url += f"{quote_plus(username)}:{quote_plus(password)}@"

    proxy_url += f"{host}:{port}"

    return proxy_url


def test_proxy_url(url: str, ignored_addresses: CommaList) -> None:
    """Test whether, given a proxy URL and its ignored addresses, "the internet"
    is still accessible. We make a request to `Constants.PROXY_TEST_URL` to test.

    Args:
        url (str): The URL to the proxy.
        ignored_addresses (CommaList): The addresses that should be ignored.
            Allowed to be an empty list.

    Raises:
        ClientNotWorking: Can't make a connection to the proxy.
        CredentialInvalid: Connection made to proxy, but credentials are invalid.

    Returns:
        None: Connection successful.
    """
    # I recognise that technically this is a race condition where new requests
    # that are ran or sessions that are created while this function is running
    # will use the given proxy URL even though it's not validated. The
    # probability is small enough that in my opinion it's fine. We can pass the
    # proxies in an argument value, but not the NO_PROXY value. So we are forced
    # to use the environment variables to test properly.

    old_proxy_url = environ.get('HTTP_PROXY', '')
    old_no_proxy = CommaList(environ.get('NO_PROXY', ''))

    apply_proxy(url, ignored_addresses)

    with Session() as session:
        try:
            response = session.get(Constants.PROXY_TEST_URL)
            if response.status_code == 407:
                raise CredentialInvalid()

        except RequestException:
            raise ClientNotWorking(BrokenClientReason.CONNECTION_ERROR)

    apply_proxy(old_proxy_url, old_no_proxy)
    return


def apply_proxy(url: str, ignored_addresses: CommaList) -> None:
    """Set the appropriate environment variables to set the proxy to be used
    globally by the application.

    Args:
        url (str): The proxy URL.
        ignored_addresses (CommaList): The addresses to ignore.
    """
    environ['HTTP_PROXY'] = url
    environ['HTTPS_PROXY'] = url
    environ['NO_PROXY'] = str(ignored_addresses)
    return


# region Multiprocessing
context: Callable[[], AppContext]


def _create_context(
    log_level: int,
    log_folder: str,
    log_file: str,
    db_folder: str,
    ws_queue: SimpleQueue[Dict[str, Any]]
):
    """
    Should run inside a new subprocess to setup logging, the database and
    websocket. Also offers a Flask application context via the `context` var.
    """
    from backend.internals.server import setup_process

    globals()['context'] = setup_process(
        log_level,
        log_folder, log_file,
        db_folder,
        ws_queue
    )
    return


def _pool_apply_func(args=(), kwds={}):
    func, value = args
    with context():
        return func(*value, **kwds)


def _pool_map_func(func_value):
    func, value = func_value
    with context():
        return func(value)


def _pool_starmap_func(func, *args):
    with context():
        return func(*args)


class PortablePool(Pool):
    """
    A multiprocessing pool where the processes run in a proper environment.
    Logging, the database and the websocket are set up, and everything
    is run inside a Flask application context.
    """

    def __init__(self, max_processes: Union[int, None] = None) -> None:
        """Setup an instance.

        Args:
            max_processes (Union[int, None], optional): The amount of processes
                that the pool should manage. Given value is limited to CPU count.
                Give `None` for default, which is CPU count.
                Defaults to None.
        """
        from backend.internals.db import DBConnection
        from backend.internals.server import WebSocket

        if max_processes is None:
            processes = None
        else:
            processes = min(cpu_count() or 1, max_processes)

        log_level = LOGGER.root.level
        log_filepath = get_log_filepath()
        log_folder = dirname(log_filepath)
        log_file = basename(log_filepath)
        db_folder = dirname(DBConnection.default_file)
        ws_queue = WebSocket().client_manager.queue

        super().__init__(
            processes=processes,
            initializer=_create_context,
            initargs=(
                log_level,
                log_folder,
                log_file,
                db_folder,
                ws_queue
            )
        )
        return

    def apply(
        self,
        func: Callable[..., U],
        args: Iterable[Any] = (),
        kwds: Mapping[str, Any] = {}
    ) -> U:
        new_args = (func, args)
        new_func = _pool_apply_func
        return super().apply(new_func, new_args, kwds)

    def apply_async(
        self,
        func,
        args=(),
        kwds={},
        callback=None,
        error_callback=None
    ):
        new_args = (func, args)
        new_func = _pool_apply_func
        return super().apply_async(
            new_func, new_args, kwds,
            callback, error_callback
        )

    def map(
        self,
        func: Callable[[T], U],
        iterable: Iterable[T],
        chunksize: Union[int, None] = None
    ) -> List[U]:
        new_iterable = ((func, i) for i in iterable)
        new_func = _pool_map_func
        return super().map(new_func, new_iterable, chunksize)

    def imap(
        self,
        func: Callable[[T], U],
        iterable: Iterable[T],
        chunksize: Union[int, None] = 1
    ) -> IMapIterator[U]:
        new_iterable = ((func, i) for i in iterable)
        new_func = _pool_map_func
        return super().imap(new_func, new_iterable, chunksize)

    def imap_unordered(
        self,
        func: Callable[[T], U],
        iterable: Iterable[T],
        chunksize: Union[int, None] = 1
    ) -> IMapIterator[U]:
        new_iterable = ((func, i) for i in iterable)
        new_func = _pool_map_func
        return super().imap_unordered(new_func, new_iterable, chunksize)

    def map_async(
        self,
        func,
        iterable,
        chunksize=None,
        callback=None,
        error_callback=None
    ):
        new_iterable = ((func, i) for i in iterable)
        new_func = _pool_map_func
        return super().map_async(
            new_func,
            new_iterable,
            chunksize,
            callback,
            error_callback
        )

    def starmap(
        self,
        func: Callable[..., U],
        iterable: Iterable[Iterable[T]],
        chunksize: Union[int, None] = None
    ) -> List[U]:
        new_iterable = ((func, *i) for i in iterable)
        new_func = _pool_starmap_func
        return super().starmap(new_func, new_iterable, chunksize)

    def istarmap_unordered(
        self,
        func: Callable[..., U],
        iterable: Iterable[Iterable[T]],
        chunksize: Union[int, None] = 1
    ) -> IMapIterator[U]:
        "A combination of starmap and imap_unordered."
        new_iterable = ((func, i) for i in iterable)
        new_func = _pool_apply_func
        return super().imap_unordered(new_func, new_iterable, chunksize)

    def starmap_async(
        self,
        func,
        iterable,
        chunksize=None,
        callback=None,
        error_callback=None
    ):
        new_iterable = ((func, *i) for i in iterable)
        new_func = _pool_starmap_func
        return super().starmap_async(
            new_func,
            new_iterable,
            chunksize,
            callback,
            error_callback
        )
