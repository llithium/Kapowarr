//
// General functions
//
function twoDigits(n) {
	return n.toLocaleString("en", { minimumFractionDigits: 2 });
};

// Icons are parsed once and then copied, as long lists set one per row.
const parsedIcons = new Map();
function setIcon(container, icon, title='') {
	container.title = title;
	let parsed = parsedIcons.get(icon);
	if (parsed === undefined) {
		parsed = document.createElement('template');
		parsed.innerHTML = icon;
		parsedIcons.set(icon, parsed);
	}
	container.replaceChildren(parsed.content.cloneNode(true));
};

function setImage(container, img, title='') {
	container.title = title;
	container.querySelector('img').src = `${url_base}/static/img/${img}`;
};

function hide(to_hide, to_show=null) {
	to_hide.forEach(el => el.classList.add('hidden'));
	if (to_show !== null)
		to_show.forEach(el => el.classList.remove('hidden'));
};

async function fetchAPI(endpoint, api_key, params={}, json_return=true) {
	return fetch(buildAPIUrl(endpoint, api_key, params))
	.then(response => {
		if (!response.ok) return Promise.reject(response);
		if (json_return)
			return response.json();
		else
			return response;
	})
	.catch(response => {
		if (response.status === 401) {
			setLocalStorage({api_key: null})
			window.location.href = `${url_base}/login?redirect=${window.location.pathname}`;
		};
		return Promise.reject(response);
	});
};

async function sendAPI(method, endpoint, api_key, params={}, body={}) {
	const multipart = body instanceof FormData;
	return fetch(buildAPIUrl(endpoint, api_key, params), {
		method,
		...(multipart ? {} : {headers: {'Content-Type': 'application/json'}}),
		body: multipart ? body : JSON.stringify(body)
	})
	.then(response => {
		if (!response.ok) return Promise.reject(response);
		return response
	})
	.catch(response => {
		if (response.status === 401) {
			setLocalStorage({api_key: null})
			window.location.href = `${url_base}/login?redirect=${window.location.pathname}`;
		};
		return Promise.reject(response);
	});
};

async function apiError(error) {
	try { return await error.json(); } catch (_) { return {}; }
};

// The version changes whenever the cover does, so the browser can keep it.
function coverUrl(volume_id, api_key, version=null) {
	const params = {};
	if (version) params.v = version;
	return buildAPIUrl(`/volumes/${volume_id}/cover`, api_key, params);
};

function buildAPIUrl(endpoint, api_key, params={}) {
	const query = new URLSearchParams({api_key: api_key ?? ''});
	Object.entries(params).forEach(([key, value]) => query.set(key, value));
	return `${url_base}/api${endpoint}?${query}`;
};

//
// Icons
//
const icons = {
	monitored: '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:svgjs="http://svgjs.com/svgjs" version="1.1" width="256" height="256" x="0" y="0" viewBox="0 0 24 24" style="enable-background:new 0 0 512 512" xml:space="preserve"><g><path d="M2.849,23.55a2.954,2.954,0,0,0,3.266-.644L12,17.053l5.885,5.853a2.956,2.956,0,0,0,2.1.881,3.05,3.05,0,0,0,1.17-.237A2.953,2.953,0,0,0,23,20.779V5a5.006,5.006,0,0,0-5-5H6A5.006,5.006,0,0,0,1,5V20.779A2.953,2.953,0,0,0,2.849,23.55Z"/></g></svg>',
	unmonitored: '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:svgjs="http://svgjs.com/svgjs" version="1.1" width="256" height="256" x="0" y="0" viewBox="0 0 24 24" style="enable-background:new 0 0 512 512" xml:space="preserve"><g><path d="M20.137,24a2.8,2.8,0,0,1-1.987-.835L12,17.051,5.85,23.169a2.8,2.8,0,0,1-3.095.609A2.8,2.8,0,0,1,1,21.154V5A5,5,0,0,1,6,0H18a5,5,0,0,1,5,5V21.154a2.8,2.8,0,0,1-1.751,2.624A2.867,2.867,0,0,1,20.137,24ZM6,2A3,3,0,0,0,3,5V21.154a.843.843,0,0,0,1.437.6h0L11.3,14.933a1,1,0,0,1,1.41,0l6.855,6.819a.843.843,0,0,0,1.437-.6V5a3,3,0,0,0-3-3Z"/></g></svg>'
};

const images = {
	check: 'check.svg',
	cancel: 'cancel.svg'
};

//
// Tasks
//
const task_to_button = {};
const active_tasks = new Set();
function mapButtons(id) {
	if (window.location.pathname === (url_base + '/')) {
		task_to_button['search_all'] = {
			'button': document.querySelector('#searchall-button'),
			'icon': `${url_base}/static/img/search.svg`,
			'loading_icon': `${url_base}/static/img/loading.svg`
		};
		task_to_button['update_all'] = {
			'button': document.querySelector('#updateall-button'),
			'icon': `${url_base}/static/img/refresh.svg`,
			'loading_icon': `${url_base}/static/img/loading.svg`
		};

	} else if (window.location.pathname === (url_base + '/system/tasks')) {
		document.querySelectorAll('.task-interval-table > tbody > tr').forEach(entry => {
			task_to_button[entry.dataset.task_name] = {
				'button': entry.querySelector('button'),
				'icon': `${url_base}/static/img/refresh.svg`,
				'loading_icon': `${url_base}/static/img/loading.svg`
			};
		});

	} else if (id !== null) {
		task_to_button[`refresh_and_scan#${id}`] = {
			'button': document.querySelector('#refresh-button'),
			'icon': `${url_base}/static/img/refresh.svg`,
			'loading_icon': `${url_base}/static/img/loading.svg`
		};
		task_to_button[`auto_search#${id}`] = {
			'button': document.querySelector('#autosearch-button'),
			'icon': `${url_base}/static/img/search.svg`,
			'loading_icon': `${url_base}/static/img/loading.svg`
		};
		task_to_button[`mass_rename#${id}`] = {
			'button': document.querySelector('#rename-button'),
			'icon': `${url_base}/static/img/rename.svg`,
			'loading_icon': `${url_base}/static/img/loading.svg`
		};
		task_to_button[`mass_convert#${id}`] = {
			'button': document.querySelector('#convert-button'),
			'icon': `${url_base}/static/img/convert.svg`,
			'loading_icon': `${url_base}/static/img/loading.svg`
		};

		document.querySelectorAll('.issue-entry').forEach(entry => {
			// The row shows a small spinner while a task runs for that issue.
			const busy = entry.querySelector('.issue-busy');
			for (const action of ['auto_search_issue', 'mass_rename_issue', 'mass_convert_issue'])
				task_to_button[`${action}#${id}#${entry.dataset.id}`] = {
					'button': busy,
					'icon': `${url_base}/static/img/search.svg`,
					'loading_icon': `${url_base}/static/img/loading.svg`
				};
		});
	};
	active_tasks.forEach(task => {
		if (task_to_button[task]?.button) spinButton(task);
	});
};

function buildTaskString(task) {
	let task_string = task.action;
	if (task.volume_id !== null) {
		task_string += `#${task.volume_id}`;
		if (task.issue_id !== null) {
			task_string += `#${task.issue_id}`;
		};
	};
	return task_string;
};

function setTaskMessage(message) {
	const table = document.querySelector('#task-queue');
	table.innerHTML = '';
	table.title = message;
	if (message !== '') {
		const entry = document.createElement('p');
		entry.innerText = message;
		table.appendChild(entry);
	};
};

function spinButton(task_string) {
	const button_info = task_to_button[task_string];
	const icon = button_info.button.querySelector('img');

	if (icon.src === button_info.loading_icon)
		return;

	icon.src = button_info.loading_icon;
	icon.classList.add('spinning');
	button_info.button.closest('.issue-actions')?.querySelector('summary').setAttribute('aria-busy', 'true');
};

function unspinButton(task_string) {
	const button_info = task_to_button[task_string];
	const icon = button_info.button.querySelector('img');

	if (icon.src === button_info.icon)
		return;

	icon.src = button_info.icon;
	icon.classList.remove('spinning');
	button_info.button.closest('.issue-actions')?.querySelector('summary').removeAttribute('aria-busy');
};

function fillTaskQueue(api_key) {
	fetch(`${url_base}/api/system/tasks?api_key=${api_key}`, {
		'priority': 'low'
	})
	.then(response => {
		if (!response.ok) return Promise.reject(response.status);
		return response.json();
	})
	.then(json => {
		setTaskMessage(json.result[0]?.message || '');
		active_tasks.clear();
		json.result.forEach(task => {
			const task_string = buildTaskString(task);
			active_tasks.add(task_string);
			if (task_to_button[task_string]?.button)
				spinButton(task_string);
		});
	})
	.catch(e => {
		if (e === 401) {
			setLocalStorage({api_key: null})
			window.location.href =
				`${url_base}/login?redirect=${window.location.pathname}`;
		}
	});
};

function handleTaskAdded(data) {
	const task_string = buildTaskString(data);
	active_tasks.add(task_string);
	if (task_to_button[task_string]?.button)
		spinButton(task_string);
};

function handleTaskRemoved(data) {
	setTaskMessage('');

	const task_string = buildTaskString(data);
	active_tasks.delete(task_string);
	if (task_to_button[task_string]?.button)
		unspinButton(task_string);
};

function connectToWebSocket(api_key) {
	const socket = io({
		path: `${url_base}/api/socket.io`,
		transports: ["polling"],
		upgrade: false,
		autoConnect: false,
		closeOnBeforeunload: true,
		auth: {'api_key': api_key}
	});
	socket.on('connect', () => console.log('Connected to WebSocket'));
	socket.on('disconnect', () => console.log('Disconnected from WebSocket'));

	socket.on('task_added', handleTaskAdded);
	socket.on('task_ended', handleTaskRemoved);
	socket.on('task_status', data => setTaskMessage(data.message));
	socket.connect();
	return socket;
};

//
// Size conversion
//
const sizes = {
	'B': 1,
	'KB': 1000,
	'MB': 1000000,
	'GB': 1000000000,
	'TB': 1000000000000
};
function convertSize(size, precision=2) {
	if (size === null || size <= 0)
		return 'Unknown';

	for (const [term, division_size] of Object.entries(sizes)) {
		let resulting_size = size / division_size
		if (0 <= resulting_size && resulting_size <= 1000) {
			size = (size / division_size).toLocaleString('en', {minimumFractionDigits: precision, maximumFractionDigits: precision}) + ' ' + term;
			return size;
		};
	};

	size = (size / sizes.TB).toLocaleString('en', {minimumFractionDigits: precision, maximumFractionDigits: precision}) + ' TB';

	return size;
};

// code run on load

const url_base = document.querySelector('#url_base').dataset.value;
const main_content = document.querySelector('main');
if (main_content !== null) {
	main_content.id = 'main-content';
	main_content.tabIndex = -1;
};
document.querySelectorAll('a.current-nav').forEach(link => {
	link.setAttribute('aria-current', 'page');
});
const volume_id = parseInt(window.location.pathname.split('/').at(-1)) || null;
mapButtons(volume_id);

let socket;
setupLocalStorage();
const systemDark = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
function setupTheme() {
	const theme = getLocalStorage('theme').theme;
	document.querySelector(':root').classList.toggle(
		'dark-mode', theme === 'dark' || (theme === 'auto' && Boolean(systemDark?.matches))
	);
};
setupTheme();
systemDark?.addEventListener?.('change', setupTheme);

const socket_ready = usingApiKey()
.then(api_key => {
	fillTaskQueue(api_key);
	socket = connectToWebSocket(api_key);
	return socket;
});

document.querySelectorAll('.settings-category-picker select').forEach(select => {
	select.addEventListener('change', () => { window.location.href = select.value; });
});

const nav_toggle = document.querySelector('#toggle-nav');
const nav_bar = document.querySelector('#nav-bar');
const nav_scrim = document.querySelector('#nav-scrim');
function closeNavigation() {
	nav_bar.classList.remove('show-nav');
	nav_toggle.setAttribute('aria-expanded', 'false');
};
nav_toggle.setAttribute('aria-hidden', 'false');
nav_toggle.setAttribute('aria-expanded', 'false');
nav_toggle.onclick = () => {
	const is_open = nav_bar.classList.toggle('show-nav');
	nav_toggle.setAttribute('aria-expanded', is_open.toString());
};
nav_scrim.onclick = closeNavigation;
nav_bar.querySelectorAll('a').forEach(link => {
	link.addEventListener('click', closeNavigation);
});

document.addEventListener('click', event => {
	if (
		nav_bar.classList.contains('show-nav')
		&& !nav_bar.contains(event.target)
		&& !nav_toggle.contains(event.target)
	) {
		closeNavigation();
	};
});

document.addEventListener('keydown', event => {
	if (event.key === 'Escape' && nav_bar.classList.contains('show-nav')) {
		closeNavigation();
		nav_toggle.focus();
	};
});
