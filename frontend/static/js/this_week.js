document.addEventListener('DOMContentLoaded', () => {
    let weekOffset = 0;
    let allReleases = [];
    let cachedRootFolderId = null;

    const basePath = typeof url_base !== 'undefined'
        ? url_base
        : (document.querySelector('#url_base')?.dataset.value || '');

    const listEl = document.getElementById('this-week-list');
    const rangeEl = document.getElementById('week-range');
    const onlyLibEl = document.getElementById('only-library-toggle');

    async function getDefaultRootFolderId(apiKey) {
        if (cachedRootFolderId !== null) return cachedRootFolderId;
        const payload = await fetchAPI('/rootfolder', apiKey);
        const folders = payload.result || payload || [];
        if (!folders.length) {
            throw new Error('No root folder configured in Kapowarr Settings.');
        }
        cachedRootFolderId = folders[0].id;
        return cachedRootFolderId;
    }

    async function addVolumeAndDownload(volCvId, btnEl) {
        if (!volCvId) return;
        const allBtnsForVol = document.querySelectorAll(
            `.add-volume-btn[data-vol-cv-id="${volCvId}"]`
        );
        allBtnsForVol.forEach(b => {
            b.disabled = true;
            b.textContent = 'Adding...';
        });

        try {
            const apiKey = await usingApiKey();
            const rootFolderId = await getDefaultRootFolderId(apiKey);

            const addRes = await sendAPI('POST', '/volumes', apiKey, {}, {
                comicvine_id: Number(volCvId),
                root_folder_id: rootFolderId,
                monitor: true,
                monitoring_scheme: 'all'
            });
            const addPayload = typeof addRes.json === 'function' ? await addRes.json() : addRes;
            const createdVol = addPayload.result || addPayload;
            const newVolId = createdVol.id;

            if (newVolId) {
                allBtnsForVol.forEach(b => {
                    b.textContent = 'Searching...';
                });
                await sendAPI('POST', '/system/tasks', apiKey, {}, {
                    cmd: 'auto_search',
                    volume_id: Number(newVolId)
                });
            }

            // Update local state so all rows for this volume reflect In Library
            allReleases.forEach(r => {
                if (Number(r.volume_comicvine_id) === Number(volCvId)) {
                    r.in_library = true;
                    r.monitored = true;
                    if (newVolId) r.volume_id = newVolId;
                }
            });
            renderReleases();
        } catch (err) {
            let errMsg = err?.message || `HTTP ${err?.status || 'Error'}`;
            if (err && typeof err.json === 'function') {
                try {
                    const errBody = await err.json();
                    errMsg = errBody.error || errBody.message || errMsg;
                } catch (_) {}
            }
            allBtnsForVol.forEach(b => {
                b.disabled = false;
                b.textContent = '+ Add to Volume';
            });
            alert(`Failed to add volume: ${errMsg}`);
        }
    }
    function renderReleases() {
        const onlyLib = onlyLibEl && onlyLibEl.checked;
        const rows = onlyLib ? allReleases.filter(r => r.in_library) : allReleases;

        if (!rows.length) {
            listEl.innerHTML = '<p>No releases found for this filter.</p>';
            return;
        }

        const cardsHtml = rows.map(r => {
            const barStateClass = r.has_file
                ? 'is-downloaded'
                : (r.in_library ? 'is-in-library' : '');

            const statusLabel = r.has_file
                ? 'Downloaded'
                : (r.in_library ? (r.monitored ? 'Monitored' : 'In Library') : 'Not in Library');

            const prefixControl = r.in_library
                ? `<span class="tw-lib-pill">In Library</span>`
                : `<button type="button" class="tw-add-btn add-volume-btn" data-vol-cv-id="${r.volume_comicvine_id}">+ Add</button>`;

            const titleNode = r.in_library && r.volume_id
                ? `<a href="${basePath}/volumes/${r.volume_id}">${r.volume_name} #${r.issue_number}</a>`
                : `<span>${r.volume_name} #${r.issue_number}</span>`;

            const coverNode = r.cover_url
                ? `<img class="tw-cover" src="${r.cover_url}" alt="${r.volume_name}" loading="lazy">`
                : `<div class="tw-cover"></div>`;

            const dateAndIssue = r.issue_name
                ? `${r.store_date} • ${r.issue_name}`
                : r.store_date;

            return `
                <article class="tw-card">
                    ${coverNode}
                    <div class="tw-status-bar ${barStateClass}"></div>
                    <div class="tw-body">
                        <div class="tw-title-row">
                            ${prefixControl}
                            <strong class="tw-title">${titleNode}</strong>
                        </div>
                        <div class="tw-meta">${dateAndIssue}</div>
                        <div class="tw-meta">${statusLabel}</div>
                    </div>
                </article>
            `;
        }).join('');

        listEl.innerHTML = `<div class="tw-grid">${cardsHtml}</div>`;

        listEl.querySelectorAll('.add-volume-btn').forEach(btn => {
            btn.addEventListener('click', () => {
                addVolumeAndDownload(btn.dataset.volCvId, btn);
            });
        });
    }
    async function loadWeek(offset) {
        weekOffset = offset;
        listEl.innerHTML = 'Loading releases...';

        try {
            const apiKey = await usingApiKey();
            const payload = await fetchAPI('/this-week', apiKey, { week_offset: weekOffset });
            const data = payload.result || payload;
            rangeEl.textContent = `${data.start_date} to ${data.end_date} (${data.count} issues)`;
            allReleases = data.releases || [];
            renderReleases();
        } catch (err) {
            const msg = err && err.status ? `HTTP ${err.status}` : (err?.message || String(err));
            listEl.innerHTML = `<p>Failed to load releases: ${msg}</p>`;
        }
    }

    document.getElementById('prev-week-btn').addEventListener('click', () => loadWeek(weekOffset - 1));
    document.getElementById('curr-week-btn').addEventListener('click', () => loadWeek(0));
    document.getElementById('next-week-btn').addEventListener('click', () => loadWeek(weekOffset + 1));
    onlyLibEl.addEventListener('change', renderReleases);

    loadWeek(0);
});
