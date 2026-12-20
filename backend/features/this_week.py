# -*- coding: utf-8 -*-

from asyncio import run
from datetime import date, timedelta
from typing import Any, Dict, List, Tuple

from backend.implementations.comicvine import ComicVine
from backend.internals.db import get_db


def get_comic_week_bounds(week_offset: int = 0) -> Tuple[date, date]:
    """Return (wednesday, tuesday) bounds for the comic release week."""
    today = date.today()
    # Monday=0 .. Sunday=6 -> Wednesday=2
    days_since_wed = (today.weekday() - 2) % 7
    current_wed = today - timedelta(days=days_since_wed) + timedelta(weeks=week_offset)
    current_tue = current_wed + timedelta(days=6)
    return current_wed, current_tue


def get_this_week_releases(week_offset: int = 0) -> Dict[str, Any]:
    start_dt, end_dt = get_comic_week_bounds(week_offset)
    raw_issues = run(
        ComicVine().fetch_week_issues(
            start_dt.isoformat(),
            end_dt.isoformat()
        )
    )

    db = get_db()
    volumes_by_cv: Dict[int, Dict[str, Any]] = {}
    for row in db.execute(
        "SELECT id, comicvine_id, title, year, monitored FROM volumes"
    ):
        vol_id, cv_id, title, year, monitored = row
        if cv_id is not None:
            volumes_by_cv[int(cv_id)] = {
                "volume_id": vol_id,
                "title": title,
                "year": year,
                "monitored": bool(monitored),
            }

    issues_by_cv: Dict[int, Dict[str, Any]] = {}
    for row in db.execute(
        """
        SELECT i.comicvine_id, COUNT(inf.file_id) > 0 AS has_file
        FROM issues i
        LEFT JOIN issues_files inf ON inf.issue_id = i.id
        WHERE i.comicvine_id IS NOT NULL
        GROUP BY i.comicvine_id
        """
    ):
        icv_id, has_file = row
        issues_by_cv[int(icv_id)] = {
            "has_file": bool(has_file)
        }
    items: List[Dict[str, Any]] = []
    for raw in raw_issues:
        issue_cv_id = raw.get("id")
        vol_info = raw.get("volume") or {}
        vol_cv_id = vol_info.get("id")
        img_info = raw.get("image") or {}

        lib_vol = volumes_by_cv.get(int(vol_cv_id)) if vol_cv_id is not None else None
        lib_iss = issues_by_cv.get(int(issue_cv_id)) if issue_cv_id is not None else None

        items.append({
            "comicvine_id": issue_cv_id,
            "volume_comicvine_id": vol_cv_id,
            "volume_name": vol_info.get("name") or "Unknown Series",
            "issue_number": raw.get("issue_number") or "?",
            "issue_name": raw.get("name") or "",
            "store_date": raw.get("store_date") or raw.get("cover_date") or "",
            "cover_url": img_info.get("medium_url") or img_info.get("small_url") or "",
            "site_url": raw.get("site_detail_url") or "",
            "in_library": lib_vol is not None,
            "volume_id": lib_vol["volume_id"] if lib_vol else None,
            "monitored": lib_vol["monitored"] if lib_vol else False,
            "has_file": lib_iss["has_file"] if lib_iss else False,
        })

    return {
        "start_date": start_dt.isoformat(),
        "end_date": end_dt.isoformat(),
        "week_offset": week_offset,
        "count": len(items),
        "releases": items,
    }
