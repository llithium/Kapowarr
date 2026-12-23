// Series page: the issue list on the left, and a docked panel on the right
// that edits the series or shows the selected issue. Everything that used to
// open in a window (edit, delete, rename, convert, file matching, general
// files, issue info, download links) lives in the panel now.

const ViewEls = {
	views: {
		loading: document.querySelector('#loading-screen'),
		main: document.querySelector('main')
	},
	pre_build: {
		issue_entry: document.querySelector('.pre-build-els .issue-entry')
	},
	vol_data: {
		monitor: document.querySelector('#volume-monitor'),
		title: document.querySelector('#sp-title'),
		cover: document.querySelector('#sp-cover'),
		meta: document.querySelector('#sp-meta'),
		chips: document.querySelector('#sp-chips'),
		path: document.querySelector('#volume-path'),
		cv: document.querySelector('#sp-cv'),
		about: document.querySelector('#sp-about'),
		description: document.querySelector('#volume-description'),
		about_more: document.querySelector('#sp-about-more')
	},
	vol_edit: {
		form: document.querySelector('#sp-form'),
		monitor_new_issues: document.querySelector('#monitor-issues-input'),
		root_folder: document.querySelector('#root-folder-input'),
		volume_folder: document.querySelector('#volumefolder-input'),
		special_version: document.querySelector('#specialoverride-input'),
		save: document.querySelector('#sp-save'),
		undo: document.querySelector('#sp-undo'),
		open_folder: document.querySelector('#sp-open-folder'),
		status: document.querySelector('#sp-form-status')
	},
	tool_bar: {
		refresh: document.querySelector('#refresh-button'),
		auto_search: document.querySelector('#autosearch-button'),
		manual_search: document.querySelector('#manualsearch-button'),
		rename: document.querySelector('#rename-button'),
		convert: document.querySelector('#convert-button'),
		editor: document.querySelector('#open-editor')
	},
	panel: {
		root: document.querySelector('#sp-panel'),
		tab_series: document.querySelector('#tab-series'),
		tab_issue: document.querySelector('#tab-issue'),
		tab_links: document.querySelector('#tab-links'),
		series: document.querySelector('#panel-series'),
		issue: document.querySelector('#panel-issue'),
		links: document.querySelector('#panel-links'),
		close: document.querySelector('#close-panel')
	},
	issues_list: document.querySelector('#issues-list')
};

const enqueueFailureReasonMap = {
	webpage_broken: "The page couldn't be opened. Try again later.",
	no_matches: "Nothing on the page matches this series. Use Download anyway to get it regardless.",
	no_working_links: "Every download link on the page is broken.",
	only_rate_limited_links: "The only working links are from services that hit their download limit. Try again later.",

	link_broken: "The download link is broken.",
	link_rate_limited: "The download service hit its limit. Try again later.",
	downloads_disabled: "Downloads are turned off in Settings."
};

const EDITION_NAMES = {
	'': 'Standard', 'tpb': 'Trade paperback', 'one-shot': 'One-shot',
	'hard-cover': 'Hardcover', 'omnibus': 'Omnibus',
	'volume-as-issue': 'Volume as issue', 'cover': 'Cover', 'metadata': 'Metadata'
};

//
// Issue rows
//
function updateIssueSummary() {
	const rows = ViewEls.issues_list.querySelectorAll('.issue-entry');
	const with_files = ViewEls.issues_list.querySelectorAll('.issue-status.success');
	document.querySelector('#issue-summary').textContent =
		`${with_files.length} of ${rows.length} issues have files`;
};

// Lookups in the issue ID lists of seriesData, which are replaced (never
// changed in place) when they change. A Set per list keeps long series fast.
const listSets = new WeakMap();
function listHas(list, id) {
	if (!list) return false;
	let set = listSets.get(list);
	if (set === undefined) {
		set = new Set(list);
		listSets.set(list, set);
	}
	return set.has(id);
}

class IssueEntry {
	constructor(id, api_key, row_entry=null) {
		this.id = id;
		this.api_key = api_key;
		this.entry = row_entry !== null
			? row_entry
			: ViewEls.issues_list.querySelector(`tr[data-id="${id}"]`);
		this.monitored = this.entry.querySelector('.issue-monitored button');
		this.status = this.entry.querySelector('.issue-status');
	};

	setMonitorIcon() {
		const monitored = this.monitored.dataset.monitored === 'true';
		setIcon(this.monitored, monitored ? icons.monitored : icons.unmonitored,
			monitored ? 'Wanted: downloaded automatically once it\'s found. Click to stop.'
				: 'Not wanted. Click to download it automatically once it\'s found.');
	};

	toggleMonitored() {
		const monitored = this.monitored.dataset.monitored !== 'true';
		sendAPI('PUT', `/issues/${this.id}`, this.api_key, {}, {monitored})
		.then(() => {
			this.monitored.dataset.monitored = monitored;
			const issue = seriesIssues().find(i => i.id === this.id);
			if (issue) issue.monitored = monitored;
			this.setMonitorIcon();
			if (seriesData) {
				const wanted = new Set(seriesData.wanted_issues);
				if (monitored && issue && !issue.files.length) wanted.add(this.id);
				else wanted.delete(this.id);
				seriesData.wanted_issues = [...wanted];
				renderAutoDownload();
			}
		});
	};

	setDownloaded(downloaded, update_summary=true) {
		const to_tag = !downloaded && listHas(seriesData?.awaiting_tagging, this.id);
		const wanted = !downloaded && !to_tag && listHas(seriesData?.wanted_issues, this.id);
		this.status.classList.toggle('success', Boolean(downloaded));
		this.status.classList.toggle('error', !downloaded && !wanted && !to_tag);
		this.status.classList.toggle('wanted', wanted);
		this.status.classList.toggle('to-tag', to_tag);
		this.status.title = downloaded ? 'This issue has a file'
			: to_tag ? 'Downloaded to your folder to tag. It shows up here once you import it.'
			: wanted ? 'No file yet. Kapowarr downloads it automatically once it\'s found.'
			: 'No file for this issue yet';
		this.status.querySelector('.issue-status-label').textContent = downloaded ? 'Has file'
			: to_tag ? 'To tag' : wanted ? 'Wanted' : 'Missing';
		if (update_summary) updateIssueSummary();
	};
};

let seriesData = null;
function seriesIssues() {
	return seriesData ? seriesData.issues : [];
}

function fillTable(issues, api_key) {
	// Rows are built off the page and added in one go.
	const rows = document.createDocumentFragment();
	// Newest issue first, like the old list.
	for (let i = issues.length - 1; i >= 0; i--) {
		const obj = issues[i];
		const entry = ViewEls.pre_build.issue_entry.cloneNode(true);
		entry.dataset.id = obj.id;
		entry.tabIndex = 0;
		entry.ariaLabel = `Issue ${obj.issue_number}${obj.title ? ': ' + obj.title : ''}`;
		rows.appendChild(entry);

		const inst = new IssueEntry(obj.id, api_key, entry);
		inst.monitored.dataset.monitored = obj.monitored;
		inst.monitored.dataset.id = obj.id;
		inst.monitored.onclick = e => {
			e.stopPropagation();
			inst.toggleMonitored();
		};
		inst.setMonitorIcon();

		entry.querySelector('.issue-number').textContent = obj.issue_number;
		entry.querySelector('.issue-title-label').textContent = obj.title || `Issue #${obj.issue_number}`;
		entry.querySelector('.issue-title-label').classList.toggle('untitled', !obj.title);
		entry.querySelector('.issue-date').textContent = obj.date || '';
		entry.querySelector('.issue-inline-date').textContent = obj.date || '';
		inst.setDownloaded(obj.files.length, false);
		entry.classList.toggle('selected', obj.id === selectedIssueId);
	};
	ViewEls.issues_list.replaceChildren(rows);
	updateIssueSummary();
	applyIssueFilter();
};

let issueFilter = 'all';
function applyIssueFilter() {
	let shown = 0;
	ViewEls.issues_list.querySelectorAll('.issue-entry').forEach(row => {
		const has_file = row.querySelector('.issue-status').classList.contains('success');
		const show = issueFilter === 'all'
			|| (issueFilter === 'missing' && !has_file)
			|| (issueFilter === 'files' && has_file);
		row.classList.toggle('hidden', !show);
		if (show) shown++;
	});
	document.querySelector('#issues-empty').classList.toggle('hidden', shown > 0);
	document.querySelectorAll('.sp-issues .sp-filter button').forEach(b =>
		b.setAttribute('aria-pressed', String(b.dataset.filter === issueFilter)));
}

//
// Small helpers
//
function shortPath(filepath) {
	const folder = seriesData?.folder;
	if (folder && filepath.startsWith(folder))
		return filepath.slice(folder.length).replace(/^[\\/]/, '');
	return filepath.split(/[\\/]/).pop();
}

function fileName(path) {
	return String(path).split(/[\\/]/).pop();
}

function setStatus(el, text, error=false) {
	el.textContent = text;
	el.classList.toggle('error', error);
}

async function errorText(error) {
	const json = await apiError(error);
	return json.result?.description || json.error || 'Something went wrong.';
}

function issueLabel(issue_id) {
	const issue = seriesIssues().find(i => i.id === issue_id);
	return issue ? `#${issue.issue_number}` : `#?`;
}

//
// Header
//
const AUTO_DOWNLOAD_NAMES = {
	off: 'Off',
	new: 'New issues only',
	missing: 'Missing and new issues',
	custom: 'Picked issues'
};

// The hero line and the "Automatic downloads" section of the panel.
let nextAutoCheck = null;
function renderAutoDownload() {
	if (!seriesData) return;
	const mode = seriesData.auto_download || 'off';
	const monitor = ViewEls.vol_data.monitor;
	setIcon(monitor, mode === 'off' ? icons.unmonitored : icons.monitored,
		'Change what Kapowarr downloads for this series by itself');
	const label = document.createElement('span');
	label.textContent = `Automatic downloads: ${AUTO_DOWNLOAD_NAMES[mode]}`;
	monitor.appendChild(label);
	monitor.classList.toggle('on', mode !== 'off');

	document.querySelectorAll('input[name="auto-download"]').forEach(input => {
		input.checked = input.value === mode;
	});
	ViewEls.vol_edit.monitor_new_issues.checked = Boolean(seriesData.monitor_new_issues);
	document.querySelector('#sp-auto-new').classList.toggle('hidden', mode !== 'custom');
	ViewEls.views.main.classList.toggle('picking-issues', mode === 'custom');

	const wanted = seriesData.wanted_issues.length;
	const missing = seriesIssues().filter(i => !i.files.length).length;
	const issues = n => `${n} issue${n === 1 ? '' : 's'}`;
	const when = nextAutoCheck
		? ` Next check for new posts on GetComics: ${nextAutoCheck}.`
		: ' Kapowarr checks GetComics for new posts every 30 minutes.';
	let summary;
	if (mode === 'off')
		summary = "Kapowarr won't download anything for this series by itself.";
	else if (mode === 'new')
		summary = (wanted ? `Waiting for ${issues(wanted)} that came out recently.` : 'Waiting for the next issue to come out.') + when;
	else if (mode === 'missing')
		summary = (wanted ? `Looking for ${issues(wanted)}.`
			: missing ? 'Nothing else to look for right now.'
			: 'You have every issue. New ones download when they\'re posted.') + when;
	else
		summary = (wanted ? `Looking for ${issues(wanted)} you picked.` : 'Mark issues with the bookmark in the issue list to download them.') + (wanted ? when : '');
	if (mode !== 'off' && wanted)
		summary += ' Only new posts are checked. To search older posts now, use Auto download.';
	const to_tag = (seriesData.awaiting_tagging || []).length;
	if (to_tag)
		summary += ` ${issues(to_tag)} ${to_tag === 1 ? 'is' : 'are'} waiting in your folder to tag, so ${to_tag === 1 ? 'it isn\'t' : 'they aren\'t'} downloaded again.`;
	document.querySelector('#sp-auto-summary').textContent = summary;
	const clearAll = document.querySelector('#sp-clear-tag');
	clearAll.classList.toggle('hidden', !to_tag);
	clearAll.title = 'For files that were deleted from the folder to tag, e.g. because they were the wrong download. Automatic downloads will look for these issues again.';
	clearAll.onclick = () => clearToTag(currentApiKey, null, document.querySelector('#sp-auto-status'));

	// Status labels in the issue list follow what's wanted
	if (ViewEls.issues_list.children.length)
		seriesIssues().forEach(issue => {
			if (!issue.files.length && ViewEls.issues_list.querySelector(`tr[data-id="${issue.id}"]`))
				new IssueEntry(issue.id, currentApiKey).setDownloaded(false, false);
		});
}

function setAutoDownload(api_key, mode) {
	const status = document.querySelector('#sp-auto-status');
	setStatus(status, 'Saving…');
	return sendAPI('PUT', `/volumes/${volume_id}`, api_key, {}, {auto_download: mode})
	.then(() => fetchAPI(`/volumes/${volume_id}`, api_key))
	.then(json => {
		const data = json.result;
		seriesData.monitored = data.monitored;
		seriesData.monitor_new_issues = data.monitor_new_issues;
		seriesData.auto_download = data.auto_download;
		seriesData.wanted_issues = data.wanted_issues;
		data.issues.forEach(fresh => {
			const issue = seriesIssues().find(i => i.id === fresh.id);
			if (issue) issue.monitored = fresh.monitored;
			const row = ViewEls.issues_list.querySelector(`tr[data-id="${fresh.id}"]`);
			if (row) {
				const inst = new IssueEntry(fresh.id, api_key, row);
				inst.monitored.dataset.monitored = fresh.monitored;
				inst.setMonitorIcon();
			}
		});
		renderAutoDownload();
		setStatus(status, '');
	})
	.catch(async e => setStatus(status, `Couldn't save: ${await errorText(e)}`, true));
}

function loadNextAutoCheck(api_key) {
	fetchAPI('/system/tasks/planning', api_key)
	.then(json => {
		const task = json.result.find(t => t.task_name === 'rss_sync');
		if (!task || !task.next_run) return;
		nextAutoCheck = new Date(task.next_run * 1000)
			.toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
		renderAutoDownload();
	})
	.catch(() => {});
}

function fillHeader(data, api_key) {
	ViewEls.vol_data.cover.src = coverUrl(data.id, api_key, data.cover_version);
	ViewEls.vol_data.cover.alt = `${data.title} cover`;
	ViewEls.vol_data.title.textContent = data.title;
	document.title = `${data.title} - Kapowarr`;

	const meta = [data.year, `Volume ${data.volume_number || 1}`, data.publisher].filter(Boolean);
	ViewEls.vol_data.meta.textContent = meta.join(' · ');

	const chips = ViewEls.vol_data.chips;
	chips.innerHTML = '';
	const chip = (text, cls='') => {
		const el = document.createElement('span');
		el.className = `sp-chip ${cls}`;
		el.textContent = text;
		chips.appendChild(el);
	};
	const with_files = data.issues.filter(i => i.files.length).length;
	chip(`${with_files} of ${data.issues.length} issues`, with_files === data.issues.length && data.issues.length ? 'ok' : '');
	chip(data.total_size > 0 ? convertSize(data.total_size, 1) : '0 MB');
	chip(EDITION_NAMES[data.special_version || ''] || data.special_version);

	ViewEls.vol_data.path.textContent = data.folder;
	ViewEls.vol_data.path.title = data.folder;
	ViewEls.vol_data.cv.href = data.site_url || '#';
	ViewEls.vol_data.cv.classList.toggle('hidden', !data.site_url);
	ViewEls.vol_data.description.innerHTML = data.description || '';
	ViewEls.vol_data.about.classList.toggle('hidden', !ViewEls.vol_data.description.textContent.trim());

	ViewEls.vol_data.monitor.onclick = () => {
		openPanel('series');
		document.querySelector('#sp-auto').scrollIntoView({block: 'nearest', behavior: 'smooth'});
	};
	renderAutoDownload();
}

// The description shows its first lines. The button is only there when the
// text is longer than that, which depends on the width of the page.
function setAboutExpanded(expanded) {
	const {about, about_more, description} = ViewEls.vol_data;
	about.classList.toggle('expanded', expanded);
	about_more.textContent = expanded ? 'Show less' : 'Show more';
	about_more.setAttribute('aria-expanded', String(expanded));
	if (!expanded) description.scrollTop = 0;
	updateAboutClip();
}

function updateAboutClip() {
	const {about, about_more, description} = ViewEls.vol_data;
	if (about.classList.contains('expanded')) return;
	const clipped = description.scrollHeight > description.clientHeight + 1;
	about.classList.toggle('clipped', clipped);
	about_more.classList.toggle('hidden', !clipped);
}

//
// Loading
//
let currentApiKey = null;
function loadSeries(api_key) {
	return fetchAPI(`/volumes/${volume_id}`, api_key)
	.then(json => {
		seriesData = json.result;
		fillHeader(seriesData, api_key);
		fillTable(seriesData.issues, api_key);
		fillDetails(api_key);
		fillOtherFiles(api_key);
		loadPreviews(api_key);
		loadMatches(api_key);
		if (selectedIssueId !== null) showIssue(selectedIssueId, api_key, false);
		mapButtons(volume_id);
		hide([ViewEls.views.loading], [ViewEls.views.main]);
		updateAboutClip();
	});
}

// Rename, convert and refresh run as background tasks. Reload once none of
// this series' tasks are left, so the page shows the result.
let taskWatch = null;
function reloadWhenTasksFinish(api_key, onDone=null) {
	clearTimeout(taskWatch);
	const started = Date.now();
	const check = () => fetchAPI('/system/tasks', api_key).then(json => {
		const busy = json.result.some(t => t.volume_id === volume_id);
		if (busy && Date.now() - started < 10 * 60 * 1000) {
			taskWatch = setTimeout(check, 1000);
			return;
		}
		loadSeries(api_key).then(() => onDone && onDone());
	}).catch(() => { taskWatch = setTimeout(check, 3000); });
	taskWatch = setTimeout(check, 600);
}

function runTask(api_key, data, onDone=null) {
	return sendAPI('POST', '/system/tasks', api_key, {}, {volume_id, ...data})
	.then(() => reloadWhenTasksFinish(api_key, onDone));
}

//
// Panel
//
let selectedIssueId = null;
function openPanel(tab) {
	for (const name of ['series', 'issue', 'links']) {
		ViewEls.panel[`tab_${name}`].setAttribute('aria-selected', String(name === tab));
		ViewEls.panel[name].classList.toggle('hidden', name !== tab);
	}
	ViewEls.views.main.classList.add('panel-open');
}

function closePanel() {
	ViewEls.views.main.classList.remove('panel-open');
}

//
// Details form
//
let rootFoldersLoaded = false;
function detailsOriginal() {
	if (!seriesData) return null;
	return {
		edition: seriesData.special_version_locked ? (seriesData.special_version || '') : 'auto',
		root_folder: String(seriesData.root_folder),
		folder: seriesData.volume_folder
	};
}

function updateDetailsDirty() {
	const e = ViewEls.vol_edit, o = detailsOriginal();
	const dirty = Boolean(o) && (e.special_version.value !== o.edition
		|| e.root_folder.value !== o.root_folder || e.volume_folder.value !== o.folder);
	e.save.disabled = !dirty;
	e.undo.disabled = !dirty;
}

function resetDetails() {
	const e = ViewEls.vol_edit, o = detailsOriginal();
	if (!o) return;
	e.special_version.value = o.edition;
	if (rootFoldersLoaded) e.root_folder.value = o.root_folder;
	e.volume_folder.value = o.folder;
	updateDetailsDirty();
}

function fillDetails(api_key) {
	const auto = ViewEls.vol_edit.special_version.querySelector('option[value="auto"]');
	auto.textContent = seriesData.special_version_locked
		? 'Detect automatically'
		: `Detect automatically (${EDITION_NAMES[seriesData.special_version || ''] || seriesData.special_version})`;
	const ready = rootFoldersLoaded ? Promise.resolve() : fetchAPI('/rootfolder', api_key).then(json => {
		const select = ViewEls.vol_edit.root_folder;
		select.innerHTML = '';
		json.result.forEach(rf => {
			const option = document.createElement('option');
			option.value = rf.id;
			option.textContent = rf.folder;
			select.appendChild(option);
		});
		rootFoldersLoaded = true;
	});
	ready.then(resetDetails);
}

function saveDetails(api_key) {
	const e = ViewEls.vol_edit, o = detailsOriginal();
	if (!o || e.save.disabled) return;
	const data = {};
	if (e.root_folder.value !== o.root_folder) data.root_folder = parseInt(e.root_folder.value);
	if (e.volume_folder.value !== o.folder) data.volume_folder = e.volume_folder.value;
	if (e.special_version.value !== o.edition) {
		data.special_version_locked = e.special_version.value !== 'auto';
		if (data.special_version_locked) data.special_version = e.special_version.value || null;
	}
	e.save.disabled = e.undo.disabled = true;
	setStatus(e.status, 'Saving…');
	sendAPI('PUT', `/volumes/${volume_id}`, api_key, {}, data)
	.then(() => loadSeries(api_key))
	.then(() => setStatus(e.status, 'Saved.'))
	.catch(async error => {
		setStatus(e.status, `Couldn't save: ${await errorText(error)}`, true);
		updateDetailsDirty();
	});
}

function openFolder(api_key) {
	const e = ViewEls.vol_edit;
	e.open_folder.disabled = true;
	setStatus(e.status, '');
	sendAPI('POST', `/volumes/${volume_id}/openfolder`, api_key)
	.catch(async error => {
		const json = await apiError(error);
		if (json.error === 'FolderNotFound')
			setStatus(e.status, "This folder isn't on disk yet. Kapowarr creates it when files are added.", true);
		else
			setStatus(e.status, `Couldn't open the folder: ${json.result?.description || json.error || 'Something went wrong.'}`, true);
	})
	.finally(() => e.open_folder.disabled = false);
}

//
// Rename and convert previews
//
function renderChanges(list, mapping, limit=80) {
	list.innerHTML = '';
	for (const [before, after] of Object.entries(mapping).slice(0, limit)) {
		const item = document.createElement('li');
		const label = document.createElement('label');
		const box = document.createElement('input');
		box.type = 'checkbox';
		box.checked = true;
		box.dataset.filepath = before;
		const text = document.createElement('span');
		const from = document.createElement('span');
		from.className = 'from';
		from.textContent = shortPath(before);
		const to = document.createElement('span');
		to.className = 'to';
		to.textContent = shortPath(after);
		text.append(from, to);
		label.append(box, text);
		item.appendChild(label);
		list.appendChild(item);
	}
}

function checkedPaths(list) {
	return [...list.querySelectorAll('input[type="checkbox"]:checked')].map(b => b.dataset.filepath);
}

function setPreview(kind, mapping) {
	const count = Object.keys(mapping).length;
	const list = document.querySelector(`#${kind}-list`);
	const summary = document.querySelector(`#${kind}-summary`);
	const button = kind === 'rename' ? ViewEls.tool_bar.rename : ViewEls.tool_bar.convert;
	renderChanges(list, mapping);
	button.classList.toggle('hidden', count === 0);
	summary.classList.toggle('warn', count > 0);
	if (kind === 'rename') {
		summary.textContent = count === 0 ? 'All files follow your naming.'
			: `${count} ${count === 1 ? 'file doesn\'t' : 'files don\'t'} follow your naming yet.`;
		button.querySelector('span').textContent = count === 1 ? 'Rename 1 file' : `Rename ${count} files`;
	} else {
		summary.textContent = count === 0 ? 'All files are in your preferred format.'
			: `${count} ${count === 1 ? 'file' : 'files'} can be converted to your preferred format.`;
		button.querySelector('span').textContent = count === 1 ? 'Convert 1 file' : `Convert ${count} files`;
	}
}

let previewsRequest = 0;
function loadPreviews(api_key) {
	const request = ++previewsRequest;
	document.querySelector('#rename-summary').textContent = 'Checking file names…';
	document.querySelector('#convert-summary').textContent = 'Checking formats…';
	fetchAPI(`/volumes/${volume_id}/rename`, api_key)
	.then(json => { if (request === previewsRequest) setPreview('rename', json.result); })
	.catch(() => { document.querySelector('#rename-summary').textContent = ''; });
	fetchAPI(`/volumes/${volume_id}/convert`, api_key)
	.then(json => { if (request === previewsRequest) setPreview('convert', json.result); })
	.catch(() => { document.querySelector('#convert-summary').textContent = ''; });
	loadConvertPreference(api_key);
}

function loadConvertPreference(api_key) {
	const el = document.querySelector('#convert-preference');
	if (el.textContent !== '') return;
	fetchAPI('/settings', api_key).then(json => {
		const formats = json.result.format_preference;
		el.textContent = formats.length
			? `Preferred formats, in order: ${formats.join(', ')}.`
			: 'No preferred format is set, so nothing is converted. Set one in Media management settings.';
	});
}

function runRenameOrConvert(api_key, kind) {
	const list = document.querySelector(`#${kind}-list`);
	const paths = checkedPaths(list);
	if (!paths.length) return;
	const button = kind === 'rename' ? ViewEls.tool_bar.rename : ViewEls.tool_bar.convert;
	button.disabled = true;
	document.querySelector(`#${kind}-summary`).textContent = kind === 'rename' ? 'Renaming…' : 'Converting…';
	runTask(api_key, {
		cmd: kind === 'rename' ? 'mass_rename' : 'mass_convert',
		filepath_filter: paths
	}, () => { button.disabled = false; });
}

//
// File matching (was "Manage issues")
//
let matchOriginal = [];
let matchChanges = new Map();

function matchValue(mapping) {
	if (mapping.general_file) return 'general';
	if (!mapping.forced_match || !mapping.issue_ids.length) return mapping.issue_ids.length ? `auto:${mapping.issue_ids.join(',')}` : 'auto';
	return `issue:${mapping.issue_ids.join(',')}`;
}

function matchLabel(mapping) {
	if (mapping.general_file) return 'Other file';
	if (!mapping.issue_ids.length) return 'Not matched';
	const first = issueLabel(mapping.issue_ids[0]);
	const last = issueLabel(mapping.issue_ids[mapping.issue_ids.length - 1]);
	return mapping.issue_ids.length > 1 ? `${first} – ${last}` : first;
}

function matchOptions(select, mapping) {
	const add = (value, text) => {
		const option = document.createElement('option');
		option.value = value;
		option.textContent = text;
		select.appendChild(option);
	};
	const current = matchValue(mapping);
	add(current.startsWith('auto') ? current : 'auto',
		mapping.forced_match || !mapping.issue_ids.length
			? 'Match automatically'
			: `Automatic (${matchLabel(mapping)})`);
	if (current.startsWith('issue:') && mapping.issue_ids.length > 1)
		add(current, `${matchLabel(mapping)} (set by you)`);
	add('general', 'Other file (cover, extras)');
	for (const issue of seriesIssues())
		add(`issue:${issue.id}`, `#${issue.issue_number}${issue.title ? ' · ' + issue.title : ''}`);
	select.value = current;
}

function changeFromValue(filepath, value) {
	if (value.startsWith('auto'))
		return {filepath, issue_ids: [], general_file: false, forced_match: false};
	if (value === 'general')
		return {filepath, issue_ids: [], general_file: true, forced_match: true};
	return {filepath, issue_ids: value.slice(6).split(',').map(Number), general_file: false, forced_match: true};
}

function updateMatchButtons() {
	const changed = matchChanges.size > 0;
	document.querySelector('#match-save').classList.toggle('hidden', !changed);
	document.querySelector('#match-undo').classList.toggle('hidden', !changed);
	document.querySelector('#match-save').textContent = matchChanges.size === 1
		? 'Save 1 change' : `Save ${matchChanges.size} changes`;
}

function renderMatches() {
	const list = document.querySelector('#match-list');
	list.innerHTML = '';
	matchChanges.clear();
	updateMatchButtons();
	if (!matchOriginal.length) {
		const empty = document.createElement('li');
		empty.className = 'sp-note';
		empty.textContent = 'No files in this folder yet.';
		list.appendChild(empty);
		return;
	}
	matchOriginal.forEach(mapping => {
		const item = document.createElement('li');
		item.className = 'sp-file';
		const name = document.createElement('span');
		name.className = 'sp-file-name';
		name.textContent = shortPath(mapping.filepath);
		name.title = mapping.filepath;
		const select = document.createElement('select');
		select.setAttribute('aria-label', `Issue for ${fileName(mapping.filepath)}`);
		matchOptions(select, mapping);
		const original = select.value;
		select.onchange = () => {
			if (select.value === original) matchChanges.delete(mapping.filepath);
			else matchChanges.set(mapping.filepath, changeFromValue(mapping.filepath, select.value));
			item.classList.toggle('changed', select.value !== original);
			updateMatchButtons();
		};
		item.append(name, select);
		list.appendChild(item);
	});
}

function loadMatches(api_key) {
	return fetchAPI(`/volumes/${volume_id}/manualmatch`, api_key).then(json => {
		matchOriginal = json.result;
		renderMatches();
	});
}

function saveMatches(api_key) {
	if (!matchChanges.size) return;
	const status = document.querySelector('#match-status');
	setStatus(status, 'Saving…');
	sendAPI('PUT', `/volumes/${volume_id}/manualmatch`, api_key, {}, [...matchChanges.values()])
	.then(() => loadSeries(api_key))
	.then(() => setStatus(status, 'Matches saved.'))
	.catch(async error => setStatus(status, `Couldn't save: ${await errorText(error)}`, true));
}

//
// Other (general) files
//
function fileRow(file, label, api_key, onDeleted) {
	const item = document.createElement('li');
	item.className = 'sp-file';
	const name = document.createElement('span');
	name.className = 'sp-file-name';
	name.textContent = shortPath(file.filepath);
	name.title = file.filepath;
	const meta = document.createElement('span');
	meta.className = 'sp-file-meta';
	meta.textContent = [label, convertSize(file.size, 1)].filter(Boolean).join(' · ');
	const remove = document.createElement('button');
	remove.type = 'button';
	remove.className = 'sp-link sp-delete-file';
	remove.textContent = 'Delete';
	remove.onclick = () => {
		if (remove.dataset.confirm !== '1') {
			remove.dataset.confirm = '1';
			remove.textContent = 'Delete file?';
			setTimeout(() => { remove.dataset.confirm = ''; remove.textContent = 'Delete'; }, 4000);
			return;
		}
		sendAPI('DELETE', `/files/${file.id}`, api_key)
		.then(() => { item.remove(); onDeleted && onDeleted(); });
	};
	item.append(name, meta, remove);
	return item;
}

function fillOtherFiles(api_key) {
	const list = document.querySelector('#other-files');
	list.innerHTML = '';
	seriesData.general_files.forEach(gf =>
		list.appendChild(fileRow(gf, gf.file_type, api_key, () => loadSeries(api_key))));
	document.querySelector('#other-empty').classList.toggle('hidden', seriesData.general_files.length > 0);
}

//
// Issue details
//
function selectIssue(issue_id, api_key) {
	selectedIssueId = issue_id;
	ViewEls.issues_list.querySelectorAll('.issue-entry').forEach(row =>
		row.classList.toggle('selected', parseInt(row.dataset.id) === issue_id));
	showIssue(issue_id, api_key, true);
}

let issueRequest = 0;
function showIssue(issue_id, api_key, focusPanel) {
	const issue = seriesIssues().find(i => i.id === issue_id);
	if (!issue) return;
	const request = ++issueRequest;
	ViewEls.panel.tab_issue.textContent = `Issue #${issue.issue_number}`;
	ViewEls.panel.tab_issue.classList.remove('hidden');
	document.querySelector('#issue-info-title').textContent = issue.title
		? `#${issue.issue_number} · ${issue.title}` : `Issue #${issue.issue_number}`;
	const toTag = !issue.files.length && listHas(seriesData?.awaiting_tagging, issue.id);
	document.querySelector('#issue-info-meta').textContent =
		[issue.date ? `Released ${issue.date}` : '', issue.files.length ? 'Has file' : toTag ? 'To tag' : 'Missing'].filter(Boolean).join(' · ');
	document.querySelector('#issue-to-tag').classList.toggle('hidden', !toTag);
	document.querySelector('#issue-clear-tag').onclick = () =>
		clearToTag(api_key, issue_id, document.querySelector('#issue-status-line'));
	const desc = document.querySelector('#issue-info-desc');
	desc.innerHTML = issue.description || '';
	desc.classList.toggle('hidden', !issue.description);

	const files = document.querySelector('#issue-files-list');
	files.innerHTML = '';
	issue.files.forEach(f => files.appendChild(fileRow(f, '', api_key, () => loadSeries(api_key))));
	document.querySelector('#issue-files-empty').classList.toggle('hidden', issue.files.length > 0);

	const tidy = document.querySelector('#issue-tidy-list');
	const summary = document.querySelector('#issue-tidy-summary');
	const rename = document.querySelector('#issue-rename');
	const convert = document.querySelector('#issue-convert');
	tidy.innerHTML = '';
	rename.classList.add('hidden');
	convert.classList.add('hidden');
	setStatus(document.querySelector('#issue-status-line'), '');
	if (!issue.files.length) {
		summary.textContent = 'Nothing to rename or convert until this issue has a file.';
	} else {
		summary.textContent = 'Checking…';
		Promise.all([
			fetchAPI(`/issues/${issue_id}/rename`, api_key),
			fetchAPI(`/issues/${issue_id}/convert`, api_key)
		]).then(([renames, converts]) => {
			if (request !== issueRequest) return;
			const r = Object.keys(renames.result).length, c = Object.keys(converts.result).length;
			const notes = [];
			notes.push(r ? 'The file name doesn\'t follow your naming.' : 'The file name follows your naming.');
			if (c) notes.push('It can be converted to your preferred format.');
			summary.textContent = notes.join(' ');
			summary.classList.toggle('warn', Boolean(r || c));
			renderChanges(tidy, {...renames.result});
			rename.classList.toggle('hidden', !r);
			convert.classList.toggle('hidden', !c);
			rename.onclick = () => runIssueTask(api_key, issue_id, 'mass_rename_issue', Object.keys(renames.result));
			convert.onclick = () => runIssueTask(api_key, issue_id, 'mass_convert_issue', Object.keys(converts.result));
		}).catch(() => { summary.textContent = ''; });
	}

	document.querySelector('#issue-autosearch').onclick = () => {
		setStatus(document.querySelector('#issue-status-line'), 'Searching…');
		runTask(api_key, {cmd: 'auto_search_issue', issue_id},
			() => setStatus(document.querySelector('#issue-status-line'), 'Search finished. Anything found is in the download queue.'));
	};
	document.querySelector('#issue-manualsearch').onclick = () => showManualSearch(api_key, issue_id);
	if (focusPanel) openPanel('issue');
}

// Issues downloaded to the folder to tag show "To tag" until a file is
// imported. Clearing it (e.g. after deleting a wrong download) makes them
// missing again, so automatic downloads look for them.
function clearToTag(api_key, issue_id, status) {
	const url = issue_id === null ? `/volumes/${volume_id}/tagging` : `/issues/${issue_id}/tagging`;
	sendAPI('DELETE', url, api_key)
	.then(() => loadSeries(api_key))
	.then(() => setStatus(status, issue_id === null
		? 'Cleared. These issues show as missing again.'
		: 'Cleared. This issue shows as missing again.'))
	.catch(async e => setStatus(status, await errorText(e), true));
}

function runIssueTask(api_key, issue_id, cmd, paths) {
	const status = document.querySelector('#issue-status-line');
	setStatus(status, cmd === 'mass_rename_issue' ? 'Renaming…' : 'Converting…');
	runTask(api_key, {cmd, issue_id, filepath_filter: paths},
		() => setStatus(status, 'Done.'));
}

//
// Remove
//
function deleteVolume(api_key) {
	const delete_folder = document.querySelector('#delete-folder-input').checked;
	const status = document.querySelector('#delete-status');
	if (!window.confirm(`Remove ${seriesData.title} from your library?${delete_folder
		? ' Its folder and files will also be permanently deleted.' : ' The files stay on disk.'}`))
		return;
	setStatus(status, 'Removing…');
	sendAPI('DELETE', `/volumes/${volume_id}`, api_key, {delete_folder})
	.then(() => { window.location.href = `${url_base}/`; })
	.catch(async e => {
		const j = await apiError(e);
		const reason = j.error === 'TaskForVolumeRunning'
			? 'A task is running for this series. Try again when it finishes.'
			: j.error === 'VolumeDownloadedFor'
			? 'A download for this series is in the queue.'
			: await errorText(e);
		setStatus(status, `Couldn't remove: ${reason}`, true);
	});
}

//
// Find links: search results in the panel's Links tab
//
const specialVersionLabels = {
	'tpb': 'Trade paperback',
	'one-shot': 'One-shot',
	'hard-cover': 'Hardcover',
	'omnibus': 'Omnibus',
	'volume-as-issue': 'Volume as issue',
	'cover': 'Cover',
	'metadata': 'Metadata'
};

// What a search result contains, e.g. "Issues #1–12" or "Trade paperback".
function linkCoverage(result) {
	const parts = [];
	if (result.special_version && specialVersionLabels[result.special_version])
		parts.push(specialVersionLabels[result.special_version]);
	const number = result.issue_number;
	if (Array.isArray(number))
		parts.push(`Issues #${number[0]}–${number[1]}`);
	else if (number !== null && number !== undefined && !result.special_version)
		parts.push(`Issue #${number}`);
	if (result.volume_number !== null && result.volume_number !== undefined && !Array.isArray(result.volume_number))
		parts.push(`Vol. ${result.volume_number}`);
	if (result.year) parts.push(String(result.year));
	return parts.join(' · ');
}

// Plainer wording for why a result doesn't match.
const matchIssueLabels = {
	"Titles don't match": 'Different series title',
	'Special version conflict': 'Different edition',
	"Year doesn't match": "Year doesn't fit this series",
	"Volume numbers don't match": 'Different volume number',
	'Annual conflict': 'Annual, not regular issues (or the other way round)',
	"Issue numbers don't match": 'Wrong issue number',
	'Link is blocklisted': 'Blocked',
	'Single issues, but this series is collected volumes': 'Single issues, but this series is collected volumes'
};

let linksSearch = null;
let linksResults = [];
let linksFilter = 'match';
let linksTimer = null;

function linksStatus(text, busy=false, error=false) {
	const status = document.querySelector('#links-status');
	document.querySelector('#links-status-text').textContent = text;
	status.classList.toggle('busy', busy);
	status.classList.toggle('error', error);
}

function showManualSearch(api_key, issue_id=null) {
	const issues = seriesIssues();
	const missing = issues.filter(i => !i.files.length).length;
	const title = document.querySelector('#links-title');
	title.textContent = issue_id
		? `Links for ${seriesData.title} ${issueLabel(issue_id)}`
		: `Links for ${seriesData.title}`;
	const what = issue_id
		? issueLabel(issue_id)
		: missing ? `${missing} missing issue${missing === 1 ? '' : 's'}` : 'every issue';

	const search = {issue_id};
	linksSearch = search;
	linksResults = [];
	linksFilter = 'match';
	document.querySelector('#links-list').innerHTML = '';
	document.querySelector('#links-empty').classList.add('hidden');
	document.querySelector('.sp-links-tools').classList.add('hidden');
	document.querySelector('#links-again').onclick = () => showManualSearch(api_key, issue_id);
	ViewEls.panel.tab_links.classList.remove('hidden');
	openPanel('links');

	const started = Date.now();
	const tick = () => {
		const seconds = Math.round((Date.now() - started) / 1000);
		linksStatus(`Searching for ${what}…${seconds >= 3 ? ` ${seconds} s` : ''}`, true);
	};
	clearInterval(linksTimer);
	tick();
	linksTimer = setInterval(tick, 1000);

	const url = issue_id ? `/issues/${issue_id}/manualsearch` : `/volumes/${volume_id}/manualsearch`;
	fetchAPI(url, api_key)
	.then(json => {
		if (linksSearch !== search) return;
		linksResults = json.result;
		const matches = linksResults.filter(r => r.match).length;
		if (!matches) linksFilter = 'all';
		linksStatus(linksResults.length
			? `${matches} of ${linksResults.length} result${linksResults.length === 1 ? '' : 's'} match${matches === 1 && linksResults.length === 1 ? 'es' : ''} this ${issue_id ? 'issue' : 'series'}.`
			: 'Nothing found.');
		renderLinks(api_key);
	})
	.catch(async e => {
		if (linksSearch !== search) return;
		linksStatus(`The search failed: ${await errorText(e)}`, false, true);
	})
	.finally(() => {
		if (linksSearch === search) clearInterval(linksTimer);
	});
};

let linksApiKey = null;
function renderLinks(api_key=linksApiKey) {
	linksApiKey = api_key;
	const list = document.querySelector('#links-list');
	const empty = document.querySelector('#links-empty');
	const matches = linksResults.filter(r => r.match).length;
	const shown = linksFilter === 'match' ? linksResults.filter(r => r.match) : linksResults;

	document.querySelector('.sp-links-tools').classList.toggle('hidden', !linksResults.length);
	document.querySelectorAll('.sp-links-filter button').forEach(b => {
		b.setAttribute('aria-pressed', String(b.dataset.linksFilter === linksFilter));
		if (b.dataset.linksFilter === 'match') b.textContent = `Matches (${matches})`;
		else b.textContent = `All results (${linksResults.length})`;
	});

	list.innerHTML = '';
	shown.forEach(result => list.appendChild(linkEntry(result, api_key)));
	empty.classList.toggle('hidden', shown.length > 0);
	empty.textContent = linksResults.length
		? 'None of the results match. Show all results to see why, or download one anyway.'
		: 'No links found. Search again later, or check the title and year of this series.';
}

function linkEntry(result, api_key) {
	const issue_id = linksSearch?.issue_id ?? null;
	const entry = document.createElement('li');
	entry.className = 'sp-link-entry';
	entry.classList.toggle('no-match', !result.match);
	entry.dataset.link = result.link;

	const title = document.createElement('a');
	title.className = 'sp-link-title';
	title.href = result.link;
	title.target = '_blank';
	title.rel = 'noopener';
	title.textContent = result.display_title;

	const meta = document.createElement('p');
	meta.className = 'sp-link-meta';
	meta.textContent = [linkCoverage(result), convertSize(result.size, 1), result.indexer_title]
		.filter(Boolean).join(' · ');

	entry.append(title, meta);

	if (!result.match) {
		const why = document.createElement('p');
		why.className = 'sp-link-why';
		why.textContent = matchIssueLabels[result.match_issue] || result.match_issue || "Doesn't match";
		entry.appendChild(why);
	}

	const actions = document.createElement('div');
	actions.className = 'sp-link-actions';
	const status = document.createElement('p');
	status.className = 'sp-status';
	status.setAttribute('role', 'status');

	const blocked = (result.match_issue || '').toLowerCase().includes('blocklist');
	if (!blocked) {
		const download = document.createElement('button');
		download.type = 'button';
		download.className = result.match ? 'primary-action' : 'secondary-action';
		download.classList.add('sp-link-download');
		download.textContent = result.match ? 'Download' : 'Download anyway';
		download.title = result.match
			? 'Queue the files on this page that match this series'
			: "Queue everything on this page, even though it doesn't look like a match";
		download.onclick = () => addManualSearch(result, !result.match, download, status, api_key, issue_id);
		actions.appendChild(download);

		if (result.match) {
			const all = document.createElement('button');
			all.type = 'button';
			all.className = 'sp-link';
			all.textContent = 'All files on page';
			all.title = 'Queue every file on this page without checking it against this series, and keep the original file names';
			all.onclick = () => addManualSearch(result, true, all, status, api_key, issue_id);
			actions.appendChild(all);
		}

		const block = document.createElement('button');
		block.type = 'button';
		block.className = 'sp-link sp-link-block';
		block.textContent = 'Block';
		block.title = 'Never use this page for this series again';
		block.onclick = () => blockManualSearch(result, block, entry, status, api_key, issue_id);
		actions.appendChild(block);
	}

	entry.append(actions, status);
	if (linkDownloads.has(result.link)) showLinkDownload(entry, linkDownloads.get(result.link));
	return entry;
}

// Downloads started from the Links tab, by page link, so each card can show
// how its download is going until it's done.
const linkDownloads = new Map();
const RETRY_GRACE_MS = 30 * 1000;

function showLinkDownload(entry, state) {
	setStatus(entry.querySelector('.sp-status'), state.text, state.error);
	entry.classList.toggle('downloaded', state.phase === 'done');
	entry.querySelectorAll('.sp-link-actions button:not(.sp-link-block)').forEach(button => {
		button.disabled = state.phase !== 'failed';
		if (button.classList.contains('sp-link-download')) button.textContent =
			state.phase === 'done' ? 'Downloaded'
			: state.phase === 'failed' ? 'Try again'
			: 'Downloading';
	});
}

function updateLinkDownload(link, changes) {
	const state = Object.assign(linkDownloads.get(link), changes);
	document.querySelectorAll('#links-list .sp-link-entry').forEach(entry => {
		if (entry.dataset.link === link) showLinkDownload(entry, state);
	});
}

function linkDownloadById(id) {
	for (const [link, state] of linkDownloads)
		if (state.ids.has(id)) return [link, state];
	return [null, null];
}

function downloadProgressText(data) {
	switch (data.status) {
		case 'queued': return 'Waiting in the queue…';
		case 'paused': return 'Paused in the queue.';
		case 'downloading':
			if (!data.progress) return 'Downloading…';
			return data.size > 0
				? `Downloading… ${Math.floor(data.progress)}% of ${convertSize(data.size, 1)}`
				: `Downloading… ${convertSize(data.progress, 1)}`;
		case 'seeding': return 'Seeding…';
		case 'importing': return 'Download finished. Moving the files…';
		case 'failed': return 'That mirror failed. Trying another one…';
		case 'canceled': return 'Download canceled.';
		default: return null;
	}
}

function trackLinkDownloads(link, downloads) {
	const state = linkDownloads.get(link) || {ids: new Set(), lastStatus: 'queued'};
	clearTimeout(state.timer);
	downloads.forEach(d => state.ids.add(d.id));
	linkDownloads.set(link, state);
	updateLinkDownload(link, {phase: 'active', error: false, text: downloadProgressText({status: 'queued'})});
}

// Other downloads of this series (automatic ones, or ones from the queue page)
// also change the issue list when they finish.
const seriesDownloads = new Set();
let seriesReload = null;
function reloadSeriesSoon(api_key) {
	clearTimeout(seriesReload);
	seriesReload = setTimeout(() => loadSeries(api_key), 1000);
}

function watchLinkDownloads(api_key) {
	socket_ready.then(socket => {
		// A failed download is queued again from another mirror on the same page.
		socket.on('queue_added', data => {
			if (data.volume_id !== volume_id) return;
			seriesDownloads.add(data.id);
			const state = linkDownloads.get(data.web_link);
			if (!state || state.phase === 'done' || state.ids.has(data.id)) return;
			clearTimeout(state.timer);
			state.ids.add(data.id);
			state.lastStatus = data.status;
			updateLinkDownload(data.web_link, {phase: 'active', error: false,
				text: downloadProgressText(data) || 'Waiting in the queue…'});
		});

		socket.on('queue_status', data => {
			const [link, state] = linkDownloadById(data.id);
			if (!link) return;
			state.lastStatus = data.status;
			const text = downloadProgressText(data);
			if (text) updateLinkDownload(link, {text, error: false});
		});

		socket.on('queue_ended', data => {
			const [link, state] = linkDownloadById(data.id);
			if (seriesDownloads.delete(data.id) && !link) reloadSeriesSoon(api_key);
			if (!link) return;
			state.ids.delete(data.id);
			const failed = ['failed', 'canceled', 'shutting down'].includes(state.lastStatus);
			if (!failed) state.succeeded = true;
			if (state.ids.size) return;

			if (state.succeeded) {
				state.succeeded = false;
				const toTagBefore = new Set(seriesData?.awaiting_tagging || []);
				loadSeries(api_key).then(() => updateLinkDownload(link, {
					phase: 'done', error: false,
					text: (seriesData.awaiting_tagging || []).some(id => !toTagBefore.has(id))
						? 'Downloaded to the folder to tag.'
						: 'Downloaded.'
				}));
			} else if (state.lastStatus === 'canceled') {
				updateLinkDownload(link, {phase: 'failed', error: true, text: 'Download canceled.'});
			} else {
				// Give the retry from another mirror a moment to show up.
				state.timer = setTimeout(() => updateLinkDownload(link, {
					phase: 'failed', error: true,
					text: "The download failed and no other mirror on this page worked."
				}), RETRY_GRACE_MS);
			}
		});
	});
}

function addManualSearch(result, force, button, status, api_key, issue_id=null) {
	button.disabled = true;
	setStatus(status, 'Checking the links on the page…');
	const url = issue_id ? `/issues/${issue_id}/download` : `/volumes/${volume_id}/download`;

	sendAPI('POST', url, api_key, {}, {link: result.link, indexer_id: result.indexer_id, force_match: force})
	.then(response => response.json())
	.then(json => {
		const downloads = json.result || [];
		if (downloads.length) {
			trackLinkDownloads(result.link, downloads);
		} else {
			setStatus(status, 'Already in the queue.');
			button.textContent = 'Queued';
		}
	})
	.catch(async e => {
		const json = await apiError(e);
		button.disabled = false;
		setStatus(status, json.error === 'EnqueuingDownloadFailure'
			? (enqueueFailureReasonMap[json.result?.reason] || "Couldn't add this download. Try again.")
			: json.error
				? `Couldn't add this download: ${json.result?.description || json.error}`
				: "Couldn't add this download because Kapowarr hit an error. The log has the details.", true);
	});
};

function blockManualSearch(result, button, entry, status, api_key, issue_id) {
	button.disabled = true;
	sendAPI('POST', '/blocklist', api_key, {}, {
		web_link: result.link, web_title: result.display_title, volume_id, issue_id, reason_id: 4
	})
	.then(() => {
		result.match = false;
		result.match_issue = 'Link is blocklisted';
		renderLinks();
	})
	.catch(async e => {
		button.disabled = false;
		setStatus(status, `Couldn't block it: ${await errorText(e)}`, true);
	});
};

// code run on load

usingApiKey()
.then(api_key => {
	currentApiKey = api_key;
	loadSeries(api_key).catch(e => {
		if (e.status === 404) window.location.href = `${url_base}/`;
		else console.log(e);
	});

	ViewEls.tool_bar.refresh.onclick = () => runTask(api_key, {cmd: 'refresh_and_scan'});
	ViewEls.tool_bar.auto_search.onclick = () => runTask(api_key, {cmd: 'auto_search'});
	ViewEls.tool_bar.manual_search.onclick = () => showManualSearch(api_key);
	ViewEls.tool_bar.rename.onclick = () => runRenameOrConvert(api_key, 'rename');
	ViewEls.tool_bar.convert.onclick = () => runRenameOrConvert(api_key, 'convert');

	const edit = ViewEls.vol_edit;
	edit.form.addEventListener('submit', e => {
		e.preventDefault();
		saveDetails(api_key);
	});
	edit.undo.onclick = resetDetails;
	edit.open_folder.onclick = () => openFolder(api_key);
	[edit.special_version, edit.root_folder, edit.volume_folder].forEach(el => {
		el.addEventListener('input', updateDetailsDirty);
		el.addEventListener('change', updateDetailsDirty);
	});
	document.querySelectorAll('input[name="auto-download"]').forEach(input =>
		input.onchange = () => setAutoDownload(api_key, input.value));
	edit.monitor_new_issues.onchange = () =>
		sendAPI('PUT', `/volumes/${volume_id}`, api_key, {}, {monitor_new_issues: edit.monitor_new_issues.checked})
		.then(() => { seriesData.monitor_new_issues = edit.monitor_new_issues.checked; });
	loadNextAutoCheck(api_key);

	document.querySelector('#match-save').onclick = () => saveMatches(api_key);
	document.querySelector('#match-undo').onclick = renderMatches;
	ViewEls.vol_data.about_more.onclick = () =>
		setAboutExpanded(!ViewEls.vol_data.about.classList.contains('expanded'));
	window.addEventListener('resize', updateAboutClip);
	document.querySelector('#submit-delete').onclick = () => deleteVolume(api_key);

	ViewEls.issues_list.addEventListener('click', event => {
		const row = event.target.closest('.issue-entry');
		if (row && !event.target.closest('button')) selectIssue(parseInt(row.dataset.id), api_key);
	});
	ViewEls.issues_list.addEventListener('keydown', event => {
		const row = event.target.closest('.issue-entry');
		if (!row) return;
		if (event.key === 'Enter' || event.key === ' ') {
			event.preventDefault();
			selectIssue(parseInt(row.dataset.id), api_key);
		} else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
			event.preventDefault();
			let next = row;
			do next = event.key === 'ArrowDown' ? next.nextElementSibling : next.previousElementSibling;
			while (next && next.classList.contains('hidden'));
			if (next) {
				next.focus();
				selectIssue(parseInt(next.dataset.id), api_key);
			}
		}
	});

	watchLinkDownloads(api_key);
	socket_ready.then(socket => socket.on('downloaded_status', data => {
		if (data.volume_id !== volume_id) return;
		data.downloaded_issues.forEach(id => new IssueEntry(id, api_key).setDownloaded(true));
		data.not_downloaded_issues.forEach(id => new IssueEntry(id, api_key).setDownloaded(false));
	}));
});

ViewEls.panel.tab_series.onclick = () => openPanel('series');
ViewEls.panel.tab_issue.onclick = () => openPanel('issue');
ViewEls.panel.tab_links.onclick = () => openPanel('links');
document.querySelectorAll('.sp-links-filter button').forEach(button => button.onclick = () => {
	linksFilter = button.dataset.linksFilter;
	renderLinks();
});
ViewEls.panel.close.onclick = closePanel;
ViewEls.tool_bar.editor.onclick = () => openPanel('series');
document.querySelectorAll('.sp-issues .sp-filter button').forEach(button => button.onclick = () => {
	issueFilter = button.dataset.filter;
	applyIssueFilter();
});
document.addEventListener('keydown', event => {
	if (event.key === 'Escape' && ViewEls.views.main.classList.contains('panel-open')
	&& !document.querySelector('.window[show-window]')
	&& !event.target.closest?.('input, select, textarea'))
		closePanel();
});
