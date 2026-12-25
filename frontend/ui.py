# -*- coding: utf-8 -*-

from io import BytesIO
from json import dumps
from typing import Any

from flask import Blueprint, redirect, render_template, request, send_file

from backend.internals.server import Server

ui = Blueprint('ui', __name__)
ALLOWED_THEMES = ["", "dark-mode"]


def render(filename: str, **kwargs: Any) -> str:
    theme = ''
    if "theme" in request.cookies and request.cookies["theme"] in ALLOWED_THEMES:
        theme = request.cookies["theme"]

    return render_template(
        filename,
        url_base=Server.url_base,
        theme=theme,
        **kwargs
    )


@ui.route('/manifest.json')
def ui_manifest():
    return send_file(
        BytesIO(dumps(
            {
                "name": "Kapowarr",
                "short_name": "Kapowarr",
                "description": "Kapowarr is a software to build and manage a comic book library, fitting in the *arr suite of software.",
                "display": "standalone",
                "orientation": "portrait-primary",
                "start_url": f"{Server.url_base}/",
                "scope": f"{Server.url_base}/",
                "id": f"{Server.url_base}/",
                "background_color": "#464b51",
                "theme_color": "#ebc700",
                "icons": [
                    {
                        "src": f"{Server.url_base}/static/img/favicon.svg",
                        "type": "image/svg+xml",
                        "sizes": "any"
                    }
                ]
            },
            indent=4
        ).encode('utf-8')),
        mimetype="application/manifest+json",
        download_name="manifest.json"
    ), 200


@ui.route('/login')
def ui_login():
    return render('login.html')


@ui.route('/')
def ui_volumes():
    return render('volumes.html')


@ui.route('/add')
def ui_add_volume():
    return render('add_volume.html')


@ui.route('/library-import')
def ui_library_import():
    return render('library_import.html')


@ui.route('/volumes/<id>')
def ui_view_volume(id):
    return render('view_volume.html')


@ui.route('/activity/queue')
def ui_queue():
    return render('queue.html')


@ui.route('/activity/history')
def ui_history():
    return render('history.html')


@ui.route('/activity/blocklist')
def ui_blocklist():
    return render('blocklist.html')


@ui.route('/system/status')
def ui_status():
    return render('status.html')


@ui.route('/system/tasks')
def ui_tasks():
    return render('tasks.html')


@ui.route('/system/backups')
def ui_backup():
    return render('backups.html')


@ui.route('/settings')
def ui_settings():
    return redirect(f'{Server.url_base}/settings/mediamanagement')


@ui.route('/settings/mediamanagement')
def ui_mediamanagement():
    return render('settings_mediamanagement.html')


@ui.route('/settings/indexers')
def ui_indexers():
    return render('settings_indexers.html')


@ui.route('/settings/download')
def ui_download():
    return render('settings_download.html')


@ui.route('/settings/downloadclients')
def ui_download_clients():
    return render('settings_download_clients.html')


@ui.route('/settings/metadata')
def ui_metadata():
    return render('settings_metadata.html')


@ui.route('/settings/general')
def ui_general():
    return render('settings_general.html')
