const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const root = `${__dirname}/../..`;
const read = (file) => fs.readFileSync(`${root}/${file}`, 'utf8');

function context(overrides = {}) {
	const values = new Map();
	return {
		localStorage: {
			getItem: (key) => values.get(key) ?? null,
			setItem: (key, value) => values.set(key, String(value))
		},
		Date,
		URLSearchParams,
		console,
		...overrides
	};
}

test('desktop browser lifetime follows page close and back-forward restoration', () => {
	const listeners = new Map();
	const connections = [];
	const retries = new Map();
	class BrowserSocket {
		constructor(url, protocol) {
			assert.equal(url, 'ws://127.0.0.1:1234/');
			assert.equal(protocol, 'session-token');
			connections.push(this);
		}
		close() { this.closed = true; }
	}
	vm.runInNewContext(read('frontend/static/js/desktop.js'), {
		document: { currentScript: { dataset: {
			sessionUrl: 'ws://127.0.0.1:1234/', sessionProtocol: 'session-token'
		} } },
		window: { addEventListener: (event, callback) => listeners.set(event, callback) },
		WebSocket: BrowserSocket,
		setTimeout: (callback) => { const id = retries.size + 1; retries.set(id, callback); return id; },
		clearTimeout: (id) => retries.delete(id)
	});
	assert.equal(connections.length, 1);
	listeners.get('pagehide')();
	assert.equal(connections[0].closed, true);
	listeners.get('pageshow')();
	assert.equal(connections.length, 2);
	connections[0].onclose(); // A delayed event from the page's previous connection.
	assert.equal(retries.size, 0);
	connections[1].onclose();
	assert.equal(retries.size, 1);
	[...retries.values()][0]();
	assert.equal(connections.length, 3);
	listeners.get('pagehide')();
	assert.equal(connections[2].closed, true);
});

test('shared storage repairs missing and invalid values', () => {
	const ctx = context();
	vm.runInNewContext(read('frontend/static/js/storage.js'), ctx);
	ctx.localStorage.setItem('kapowarr', '{invalid');
	vm.runInNewContext("setLocalStorage({theme: 'dark'})", ctx);
	assert.deepEqual(
		JSON.parse(
			JSON.stringify(
				vm.runInNewContext("getLocalStorage('theme', 'api_key')", ctx)
			)
		),
		{ theme: 'dark', api_key: null }
	);
	for (const invalid of ['null', '[]', 'false']) {
		ctx.localStorage.setItem('kapowarr', invalid);
		assert.equal(
			vm.runInNewContext("getLocalStorage('api_key').api_key", ctx),
			null
		);
	}
});

test('general API URL builder encodes query values', () => {
	const makeElement = () => ({
		dataset: { value: '/kapowarr' },
		classList: { add() {}, remove() {}, toggle() {} },
		querySelectorAll: () => [],
		setAttribute() {},
		focus() {}
	});
	const ctx = context({
		url_base: '/kapowarr',
		window: { location: { pathname: '/other' } },
		document: {
			querySelector: () => makeElement(),
			querySelectorAll: () => [],
			addEventListener() {}
		},
		usingApiKey: () => new Promise(() => {}),
		io: () => ({ on() {}, connect() {} }),
		setTimeout
	});
	vm.runInNewContext(
		read('frontend/static/js/storage.js') +
			read('frontend/static/js/general.js'),
		ctx
	);
	assert.equal(
		vm.runInNewContext(
			"buildAPIUrl('/volumes/search', 'a&b', {query: 'Saga & Batman', offset: 2})",
			ctx
		),
		'/kapowarr/api/volumes/search?api_key=a%26b&query=Saga+%26+Batman&offset=2'
	);
});

test('usingApiKey handles fresh storage and legacy millisecond timestamps', async () => {
	const ctx = context({
		url_base: '/kapowarr',
		Date: { now: () => 1700000000000 },
		fetch: async () => ({
			ok: true,
			json: async () => ({ result: { api_key: 'fresh-key' } })
		})
	});
	vm.runInNewContext(
		read('frontend/static/js/storage.js') + read('frontend/static/js/auth.js'),
		ctx
	);
	assert.equal(
		await vm.runInNewContext('usingApiKey(false)', ctx),
		'fresh-key'
	);
	assert.equal(
		JSON.parse(ctx.localStorage.getItem('kapowarr')).last_login,
		1700000000
	);
	ctx.localStorage.setItem(
		'kapowarr',
		JSON.stringify({ api_key: 'existing', last_login: 1699999999000 })
	);
	ctx.fetch = async () => {
		throw new Error('legacy key unexpectedly refreshed');
	};
	assert.equal(await vm.runInNewContext('usingApiKey(false)', ctx), 'existing');
	ctx.localStorage.setItem(
		'kapowarr',
		JSON.stringify({
			api_key: 'expired',
			last_login: 1699800000000,
			theme: 'dark'
		})
	);
	ctx.fetch = async () => ({
		ok: true,
		json: async () => ({ result: { api_key: 'renewed' } })
	});
	assert.equal(await vm.runInNewContext('usingApiKey(false)', ctx), 'renewed');
	assert.equal(JSON.parse(ctx.localStorage.getItem('kapowarr')).theme, 'dark');
});

test('login script can load with shared storage and authentication stubs', async () => {
	const makeElement = () => ({
		dataset: { value: '/kapowarr' },
		classList: { add() {}, remove() {} },
		focus() {},
		action: ''
	});
	const ctx = context({
		url_base: '/kapowarr',
		Date: { now: () => 1700000000000 },
		window: { location: { pathname: '/login', search: '', href: '' } },
		document: { querySelector: (selector) => makeElement() },
		fetch: async (url) =>
			url.endsWith('/api/auth')
				? { ok: true, json: async () => ({ result: { api_key: 'key' } }) }
				: {
						ok: true,
						json: async () => ({ result: { authentication_method: 1 } })
					}
	});
	vm.runInNewContext(
		read('frontend/static/js/storage.js') +
			read('frontend/static/js/auth.js') +
			read('frontend/static/js/login.js'),
		ctx
	);
	await new Promise((resolve) => setImmediate(resolve));
	assert.equal(JSON.parse(ctx.localStorage.getItem('kapowarr')).api_key, 'key');
});

function element() {
	const classes = new Set();
	return {
		dataset: {},
		innerText: '',
		value: '',
		classList: {
			add: (...names) => names.forEach((name) => classes.add(name)),
			remove: (...names) => names.forEach((name) => classes.delete(name)),
			contains: (name) => classes.has(name)
		},
		querySelector: () => element(),
		querySelectorAll: () => [],
		remove() {},
		cloneNode: () => element(),
		appendChild() {},
		setAttribute() {},
		focus() {},
		onclick: null
	};
}

function loadDownloadClients(ctx, elements = new Map()) {
	ctx.document = {
		querySelector: (selector) => elements.get(selector) || element(),
		querySelectorAll: () => []
	};
	ctx.usingApiKey = () => new Promise(() => {});
	ctx.fetchAPI = () => new Promise(() => {});
	ctx.hide = (toHide, toShow = []) => {
		toHide.forEach((e) => e.classList.add('hidden'));
		toShow.forEach((e) => e.classList.remove('hidden'));
	};
	ctx.showWindow = () => {};
	vm.runInNewContext(
		read('frontend/static/js/settings_download_clients.js'),
		ctx
	);
}

test('torrent test reports both success and failure states', async () => {
	const elements = new Map([
		['#add-error', element()],
		['#add-torrent-form tbody', element()],
		['#test-torrent-add', element()]
	]);
	elements.get('#add-torrent-form tbody').dataset.type = 'qbit';
	elements.get('#add-torrent-form tbody').querySelector = () => ({
		value: 'value'
	});
	const ctx = context({
		sendAPI: async () => ({
			json: async () => ({ result: { success: true, description: '' } })
		})
	});
	loadDownloadClients(ctx, elements);
	assert.equal(await vm.runInNewContext('testAddTorrent("key")', ctx), true);
	assert.equal(elements.get('#add-error').classList.contains('hidden'), true);
	ctx.sendAPI = async () => ({
		json: async () => ({ result: { success: false, description: 'bad' } })
	});
	assert.equal(await vm.runInNewContext('testAddTorrent("key")', ctx), false);
	assert.equal(elements.get('#add-error').innerText, 'bad');
	assert.equal(elements.get('#add-error').classList.contains('hidden'), false);
});

test(
	'remote mapping deletion waits for success and preserves rows on failure',
	{ timeout: 1000 },
	async () => {
		const row = element();
		const error = element();
		let removed = false;
		row.remove = () => {
			removed = true;
		};
		const ctx = context();
		loadDownloadClients(
			ctx,
			new Map([
				['#remote-mapping-list > tr[data-id="4"]', row],
				['#remote-mapping-error', error]
			])
		);
		ctx.usingApiKey = async () => 'key';
		let resolveDelete;
		const response = new Promise((resolve) => {
			resolveDelete = resolve;
		});
		let requestStarted;
		const started = new Promise((resolve) => {
			requestStarted = resolve;
		});
		ctx.sendAPI = () => {
			requestStarted();
			return response;
		};
		const deletion = vm.runInNewContext('deleteRemoteMapping(4)', ctx);
		await started;
		assert.equal(removed, false);
		resolveDelete({});
		await deletion;
		assert.equal(removed, true);

		removed = false;
		ctx.sendAPI = async () => {
			throw new Error('failed');
		};
		await vm.runInNewContext('deleteRemoteMapping(4)', ctx);
		assert.equal(removed, false);
		assert.equal(error.innerText, 'Failed to delete remote path mapping');
		assert.equal(error.classList.contains('hidden'), false);
	}
);

function libraryContext(overrides = {}) {
	const elements = new Map();
	const element = selector => {
		if (!elements.has(selector)) elements.set(selector, {
			value: '', checked: false, style: {}, dataset: {},
			classList: { add() {}, remove() {}, toggle() {} },
			querySelector: child => element(`${selector} ${child}`),
			querySelectorAll: () => [],
			hasAttribute: () => false
		});
		return elements.get(selector);
	};
	const ctx = context({
		document: { querySelector: element },
		hide: (_, visible) => { ctx.visible = visible[0]; },
		window: { confirm: () => false },
		...overrides
	});
	vm.createContext(ctx);
	vm.runInContext(read('frontend/static/js/volumes.js').split('// code run on load')[0], ctx);
	vm.runInContext('populateLibrary = () => {}; updateSelection = () => {};', ctx);
	return { ctx, element, run: code => vm.runInContext(code, ctx) };
}

test('library search ignores old responses and recovers from a failed request', async () => {
	const pending = [];
	const { ctx, element, run } = libraryContext({
		fetchAPI: () => new Promise((resolve, reject) => pending.push({ resolve, reject }))
	});
	run("fetchLibrary('key')");
	element('#search-input').value = 'new query';
	run("fetchLibrary('key')");
	pending[1].resolve({ result: [] });
	await new Promise(setImmediate);
	assert.equal(element('#library-empty-title').textContent, 'No matching comics');
	pending[0].resolve({ result: [{ id: 1 }] });
	await new Promise(setImmediate);
	assert.equal(ctx.visible, element('#empty-library'));
	run("fetchLibrary('key')");
	pending[2].reject(new Error('Offline'));
	await new Promise(setImmediate);
	assert.equal(ctx.visible, element('#library-error'));
	run("fetchLibrary('key')");
	pending[3].resolve({ result: [{ id: 1 }] });
	await new Promise(setImmediate);
	assert.equal(ctx.visible, element('#library-container'));
});

test('bulk actions require a selection and deletion requires confirmation', () => {
	let calls = 0;
	const { run } = libraryContext({ sendAPI: () => { calls++; } });
	run("runAction('key', 'delete')");
	assert.equal(calls, 0);
	run('selectedVolumes.add(1)');
	run("runAction('key', 'delete', {delete_folder: true})");
	assert.equal(calls, 0);
});

test('library selection supports single, toggle and range picks within the publisher shown', () => {
	const { run } = libraryContext();
	run(`[
		{id: 1, publisher: 'DC Comics'}, {id: 2, publisher: 'Image'},
		{id: 3, publisher: 'DC Comics'}, {id: 4, publisher: null}, {id: 5, publisher: 'DC Comics'}
	].forEach(v => libraryVolumes.set(v.id, v))`);
	const selected = () => JSON.stringify([...run('selectedVolumes')].sort());

	run("clickSelect({}, 1)");
	assert.equal(selected(), '[1]');
	run("clickSelect({shiftKey: true}, 4)");
	assert.equal(selected(), '[1,2,3,4]');
	run("clickSelect({ctrlKey: true}, 2)");
	assert.equal(selected(), '[1,3,4]');

	// A range only covers series from the publisher being shown.
	run("activePublisher = 'DC Comics'; clickSelect({}, 1); clickSelect({shiftKey: true}, 5)");
	assert.equal(selected(), '[1,3,5]');
	assert.equal(run('JSON.stringify(visibleVolumeIds())'), '[1,3,5]');
	run('activePublisher = UNKNOWN_PUBLISHER');
	assert.equal(run('JSON.stringify(visibleVolumeIds())'), '[4]');
});

test('publisher list sorts names, counts series and puts unknown publishers last', () => {
	const { run } = libraryContext();
	run(`[
		{id: 1, publisher: 'image'}, {id: 2, publisher: null},
		{id: 3, publisher: 'DC Comics'}, {id: 4, publisher: 'DC Comics'}
	].forEach(v => libraryVolumes.set(v.id, v))`);
	assert.equal(
		run('JSON.stringify(publisherCounts())'),
		JSON.stringify([['DC Comics', 2], ['image', 1], ['Unknown publisher', 1]])
	);
});

test('publisher chips show the biggest publishers and keep the one being shown', () => {
	const { run } = libraryContext();
	const counts = `[['Avatar Press', 37], ['Chaos! Comics', 105], ['DC Comics', 356],
		['Dynamite', 128], ['Image', 90], ['Marvel', 300], ['Oni Press', 12], ['Unknown publisher', 400]]`;
	const names = () => JSON.parse(run(`JSON.stringify(topPublishers(${counts}, 3).map(([name]) => name))`));
	assert.deepEqual(names(), ['DC Comics', 'Marvel', 'Dynamite']);
	run("activePublisher = 'Oni Press'");
	assert.deepEqual(names(), ['Oni Press', 'DC Comics', 'Marvel', 'Dynamite']);
	run("activePublisher = 'Marvel'");
	assert.deepEqual(names(), ['DC Comics', 'Marvel', 'Dynamite']);
});

test('volumes with no issues have a finite progress bar', () => {
	const { element, run } = libraryContext();
	run("new LibraryEntry(1, 'key').setProgressBar(0, 0)");
	assert.equal(element('#list-library .vol-1 .list-prog-bar').style.width, '0%');
	assert.equal(element('#list-library .vol-1 .list-prog-container').title, 'No issues');
});

test('download events update retained data before either view exists', () => {
	const { element, run } = libraryContext();
	element('#list-library').querySelector = () => null;
	element('#table-library').querySelector = () => null;
	run(`libraryVolumes.set(1, {id: 1, issue_count: 3, issues_downloaded: 1});
		updateDownloadedStatus({volume_id: 1, downloaded_issues: [2], not_downloaded_issues: []}, 'key');`);
	assert.equal(run('libraryVolumes.get(1).issues_downloaded'), 2);
	run("updateDownloadedStatus({volume_id: 99, downloaded_issues: [2], not_downloaded_issues: []}, 'key')");
	assert.equal(run('libraryVolumes.size'), 1);
});

test('monitoring updates retained state with only the table rendered', async () => {
	const sent = [];
	const { element, run } = libraryContext({
		sendAPI: async (method, url, key, params, body) => { sent.push(body); return {}; },
		setIcon: (button, icon, label) => { button.textContent = label; },
		icons: { monitored: 'yes', unmonitored: 'no' }
	});
	element('#list-library').querySelector = () => null;
	run('libraryVolumes.set(1, {id: 1, monitored: true, issue_count: 3, issues_downloaded: 1})');
	await run("new LibraryEntry(1, 'key').setMonitored(false)");
	assert.equal(run('libraryVolumes.get(1).monitored'), false);
	assert.equal(JSON.stringify(sent.at(-1)), JSON.stringify({auto_download: 'off'}));
	assert.match(element('#table-library .vol-1 .table-monitored').textContent, /Automatic downloads are off/);
	assert.equal(element('#table-library .vol-1 .table-prog-bar').style.backgroundColor, 'var(--error-color)');
});

test('API requests preserve multipart bodies and reject unauthorized responses', async () => {
	const element = () => ({
		dataset: {value: ''},
		classList: {add() {}, remove() {}, toggle() {}},
		querySelectorAll: () => [],
		setAttribute() {}
	});
	const ctx = context({
		FormData,
		window: {location: {pathname: '/system/backups'}},
		document: {
			querySelector: element,
			querySelectorAll: () => [],
			addEventListener() {}
		},
		usingApiKey: () => new Promise(() => {}),
		fetch: async (url, options) => { ctx.request = {url, options}; return {ok: true}; }
	});
	vm.runInNewContext(read('frontend/static/js/storage.js') + read('frontend/static/js/general.js'), ctx);
	ctx.form = new FormData();
	ctx.form.append('file', new Blob(['database']), 'backup.db');
	await vm.runInNewContext("sendAPI('POST', '/system/database', 'key', {}, form)", ctx);
	assert.equal(ctx.request.options.body, ctx.form);
	assert.equal(ctx.request.options.headers, undefined);
	assert.equal(ctx.request.options.body.get('file').name, 'backup.db');
	ctx.fetch = async () => ({ok: false, status: 401});
	for (const request of ["fetchAPI('/settings', 'key')", "sendAPI('DELETE', '/settings', 'key')"]) {
		await assert.rejects(vm.runInNewContext(request, ctx), error => error.status === 401);
		assert.equal(ctx.window.location.href, '/login?redirect=/system/backups');
	}
});

function libraryImportContext() {
	const source = read('frontend/static/js/library_import.js');
	const logic = source.slice(source.indexOf('const READY_BUCKETS'), source.indexOf('// code run on load'));
	const ctx = context({});
	vm.createContext(ctx);
	vm.runInContext(logic, ctx);
	return code => vm.runInContext(code, ctx);
}

function libraryImportProgressContext() {
	const source = read('frontend/static/js/library_import.js');
	const logic = source.slice(source.indexOf('const LI_PROGRESS_STEPS'), source.indexOf('function renderLibraryImportProgress'));
	const ctx = context({});
	vm.createContext(ctx);
	vm.runInContext(logic, ctx);
	return code => vm.runInContext(code, ctx);
}

test('import progress names the step, counts and a slow cloud file', () => {
	const run = libraryImportProgressContext();
	const snapshot = {
		state: 'running',
		current: 'Image/Saga/Saga 001.cbz',
		current_for: 12,
		steps: [
			{label: 'Finding comic files', status: 'done', fraction: 1},
			{label: 'Reading filenames and ComicInfo.xml', status: 'active', done: 1234, total: 5000, unit: 'files', fraction: 0.25, eta: 200},
			{label: 'Checking series already in your library', status: 'pending', fraction: 0},
			{label: 'Looking up the rest on ComicVine', status: 'pending', fraction: 0},
			{label: 'Building the review list', status: 'pending', fraction: 0}
		]
	};
	const view = JSON.parse(run(`JSON.stringify(describeProgress(${JSON.stringify(snapshot)}))`));
	assert.equal(view.step_line, 'Step 2 of 5: Reading filenames and ComicInfo.xml');
	assert.equal(view.counts, `${(1234).toLocaleString()} of ${(5000).toLocaleString()} files`);
	assert.equal(view.eta, 'about 3 min left');
	assert.equal(view.slow_file, true);
	assert.deepEqual(view.segments.map(s => s.status), ['done', 'active', 'pending', 'pending', 'pending']);

	snapshot.current_for = 2;
	assert.equal(run(`describeProgress(${JSON.stringify(snapshot)}).slow_file`), false);

	// A running step without a total has no counts and an unknown fraction
	const placeholder = JSON.parse(run(`JSON.stringify(describeProgress(placeholderProgress('scan')))`));
	assert.equal(placeholder.counts, '');
	assert.equal(placeholder.segments[0].fraction, null);
	assert.equal(placeholder.step_line, 'Step 1 of 5: Finding comic files');
	assert.equal(run(`describeProgress(placeholderProgress('import')).step_line`), 'Importing matched series');
});

test('import progress time left reads naturally', () => {
	const run = libraryImportProgressContext();
	assert.equal(run('formatTimeLeft(null)'), '');
	assert.equal(run('formatTimeLeft(20)'), 'less than a minute left');
	assert.equal(run('formatTimeLeft(600)'), 'about 10 min left');
	assert.equal(run('formatTimeLeft(3600)'), 'about 1 h left');
	assert.equal(run('formatTimeLeft(5400)'), 'about 1 h 30 min left');
});

function importResult(group_number, filepath, cv, conflict = null) {
	return {group_number, filepath, file_title: filepath, metadata_source: 'filename', comicinfo: null, cv, conflict};
}

test('import inbox sorts series groups into buckets by match outcome', () => {
	const run = libraryImportContext();
	run(`buildGroups(${JSON.stringify([
		importResult(1, 'a1', {id: 10, match_source: 'comicinfo-id', already_added: null}),
		importResult(1, 'a2', {id: 10, match_source: 'comicinfo-id', already_added: null}),
		importResult(2, 'b', {id: 20, match_source: 'existing-library', already_added: 5}),
		importResult(3, 'c', {id: 30, match_source: 'comicvine', already_added: null}),
		importResult(4, 'd', {id: null}),
		importResult(5, 'e', {id: 50, match_source: 'comicinfo-id'}, 'already there')
	])})`);
	assert.equal(run('LIState.groups.size'), 5);
	assert.equal(run('LIState.groups.get(1).files.length'), 2);
	assert.deepEqual(
		run('JSON.stringify([...LIState.groups.values()].map(groupBucket))'),
		JSON.stringify(['new', 'existing', 'guess', 'nomatch', 'skipped'])
	);
});

test('import payload only holds ready groups, never guesses, gaps, exclusions or conflicts', () => {
	const run = libraryImportContext();
	run(`buildGroups(${JSON.stringify([
		importResult(1, 'tagged', {id: 10, match_source: 'comicinfo-id'}),
		importResult(2, 'guess', {id: 20, match_source: 'comicvine'}),
		importResult(3, 'unmatched', {id: null}),
		importResult(4, 'left-out', {id: 40, match_source: 'comicinfo-id'}),
		importResult(5, 'conflict', {id: 50, match_source: 'comicinfo-id'}, 'exists')
	])})`);
	run('LIState.groups.get(4).excluded = true');
	assert.deepEqual(JSON.parse(run('JSON.stringify(importPayload())')), [{filepath: 'tagged', id: 10, title: 'tagged'}]);

	// Accepting the guess and matching the gap by hand makes both importable.
	run("LIState.groups.get(2).manual = true; LIState.groups.get(3).cv = {id: 30}; LIState.groups.get(3).manual = true");
	assert.equal(run('groupBucket(LIState.groups.get(2))'), 'manual');
	assert.deepEqual(
		JSON.parse(run('JSON.stringify(importPayload().map(d => d.filepath))')),
		['tagged', 'guess', 'unmatched']
	);
});

test('queue move uses the row position after another download ends', () => {
	const source = read('frontend/static/js/queue.js');
	const addEntry = source.slice(source.indexOf('function addQueueEntry('), source.indexOf('function updateQueueEntry('));
	const children = [];
	const nodes = [];
	const createEntry = () => {
		const elements = new Map();
		const entry = {dataset: {}, querySelector(selector) {
			if (!elements.has(selector)) elements.set(selector, {});
			return elements.get(selector);
		}};
		nodes.push(entry);
		return entry;
	};
	const moves = [];
	const ctx = context({
		url_base: '', QEls: {queue: {children, appendChild: entry => children.push(entry)}, queue_entry: {cloneNode: createEntry}},
		updateQueueEntry() {}, moveEntry: (...args) => moves.push(args), deleteEntry() {}
	});
	vm.runInNewContext(addEntry, ctx);
	for (const id of [1, 2, 3]) {
		ctx.item = {id, title: 'Issue', volume_id: 1, source_name: 'test', web_link: '', web_title: '', web_sub_title: null};
		vm.runInNewContext("addQueueEntry('key', item)", ctx);
	}
	children.shift();
	nodes[2].querySelector('.move-up-dl').onclick();
	assert.deepEqual(moves[0], [3, 0, 'key']);
});

test('API key rotation stores the new credential before reloading the page', async () => {
	const source = read('frontend/static/js/settings_general.js');
	const rotate = source.slice(source.indexOf('function generateApiKey('), source.indexOf('// code run on load'));
	const calls = [];
	const ctx = context({
		sendAPI: async () => ({json: async () => ({result: {api_key: 'new-key'}})}),
		setLocalStorage: value => calls.push(['storage', value.api_key]),
		window: {location: {reload: () => calls.push(['reload'])}}
	});
	vm.runInNewContext(rotate, ctx);
	vm.runInNewContext("generateApiKey('old-key')", ctx);
	await new Promise(resolve => setImmediate(resolve));
	assert.deepEqual(calls, [['storage', 'new-key'], ['reload']]);
});

test('General settings load and save the Mac browser-close preference', async () => {
	const source = read('frontend/static/js/settings_general.js');
	const functions = source.slice(0, source.indexOf('function generateApiKey('));
	for (const isMacApp of [true, false]) {
		const elements = new Map();
		const querySelector = selector => {
			if (!isMacApp && selector === '#quit-on-browser-close-input') return null;
			if (!elements.has(selector)) elements.set(selector, {
				value: '', checked: true, classList: {remove() {}}
			});
			return elements.get(selector);
		};
		let saved;
		const ctx = context({
			document: {querySelector},
			getLocalStorage: () => ({theme: 'light'}),
			fetchAPI: async () => ({result: {
				quit_on_browser_close: false, proxy_ignored_addresses: []
			}}),
			sendAPI: async (...args) => {
				saved = args[4];
				return {json: async () => ({result: {}})};
			}
		});
		vm.runInNewContext(functions, ctx);
		vm.runInNewContext("fillSettings('key')", ctx);
		await new Promise(resolve => setImmediate(resolve));
		if (isMacApp) {
			const checkbox = querySelector('#quit-on-browser-close-input');
			assert.equal(checkbox.checked, false);
			checkbox.checked = true;
		}
		vm.runInNewContext("saveSettings('key')", ctx);
		await new Promise(resolve => setImmediate(resolve));
		assert.equal(saved.quit_on_browser_close, isMacApp ? true : undefined);
		assert.equal(saved.organizer_mode, false);
	}
});

test('cover progress explains counts while table progress stays compact', () => {
	const { element, run } = libraryContext();
	run("new LibraryEntry(1, 'key').setProgressBar(5, 3)");
	assert.equal(element('#list-library .vol-1 .list-prog-num').innerText, '3 of 3 issues');
	assert.equal(element('#table-library .vol-1 .table-prog-num').innerText, '3/3');
	assert.equal(element('#list-library .vol-1 .list-prog-bar').style.width, '100%');
	run("new LibraryEntry(1, 'key').setProgressBar(0, 0)");
	assert.equal(element('#list-library .vol-1 .list-prog-num').innerText, '0 of 0 issues');
});

test('issue status labels and summary follow file-status changes', () => {
	const summary = {};
	const rows = [1, 2].map(id => {
		const classes = new Set();
		const label = {};
		const status = {
			classList: {
				add: name => classes.add(name),
				remove: name => classes.delete(name),
				toggle: (name, on) => on ? classes.add(name) : classes.delete(name)
			},
			querySelector: () => label
		};
		return {
			id, classes, label, status,
			querySelector: selector => selector === '.issue-status' ? status : {}
		};
	});
	const list = {
		querySelectorAll: selector => selector === '.issue-entry'
			? rows : rows.filter(row => row.classes.has('success'))
	};
	const ctx = context({
		document: { querySelector: selector => selector === '#issues-list' ? list
			: selector === '#issue-summary' ? summary : {} },
		rows
	});
	vm.createContext(ctx);
	vm.runInContext(read('frontend/static/js/view_volume.js').split('function fillTable(')[0], ctx);
	vm.runInContext("new IssueEntry(1, 'key', rows[0]).setDownloaded(true)", ctx);
	assert.equal(rows[0].label.textContent, 'Has file');
	assert.equal(rows[0].status.title, 'This issue has a file');
	assert.equal(summary.textContent, '1 of 2 issues have files');
	vm.runInContext("new IssueEntry(2, 'key', rows[1]).setDownloaded(true)", ctx);
	assert.equal(summary.textContent, '2 of 2 issues have files');
	vm.runInContext("new IssueEntry(1, 'key', rows[0]).setDownloaded(false)", ctx);
	assert.equal(rows[0].label.textContent, 'Missing');
	assert.equal(rows[0].classes.has('error'), true);
	assert.equal(summary.textContent, '1 of 2 issues have files');
	rows.length = 0;
	vm.runInContext('updateIssueSummary()', ctx);
	assert.equal(summary.textContent, '0 of 0 issues have files');
});

test('file match choices map to the manual-match payload', () => {
	const source = read('frontend/static/js/view_volume.js');
	const ctx = vm.createContext({});
	vm.runInContext(source.slice(source.indexOf('function matchValue('), source.indexOf('function matchLabel(')), ctx);
	vm.runInContext(source.slice(source.indexOf('function changeFromValue('), source.indexOf('function updateMatchButtons(')), ctx);
	const json = code => JSON.parse(JSON.stringify(vm.runInContext(code, ctx)));
	assert.equal(json("matchValue({general_file: false, forced_match: false, issue_ids: [4]})"), 'auto:4');
	assert.equal(json("matchValue({general_file: true, forced_match: true, issue_ids: []})"), 'general');
	assert.equal(json("matchValue({general_file: false, forced_match: true, issue_ids: [4, 5]})"), 'issue:4,5');
	assert.deepEqual(json("changeFromValue('a.cbz', 'auto:4')"), {filepath: 'a.cbz', issue_ids: [], general_file: false, forced_match: false});
	assert.deepEqual(json("changeFromValue('a.cbz', 'general')"), {filepath: 'a.cbz', issue_ids: [], general_file: true, forced_match: true});
	assert.deepEqual(json("changeFromValue('a.cbz', 'issue:7,8')"), {filepath: 'a.cbz', issue_ids: [7, 8], general_file: false, forced_match: true});
});

function dialogContext() {
	const listeners = new Map();
	let document;
	class Element {
		constructor(id, children = []) {
			this.id = id;
			this.children = children;
			this.attributes = new Set();
			this.dataset = {};
			this.inert = false;
			this.tabIndex = 0;
			this.isConnected = true;
		}
		setAttribute(name) { this.attributes.add(name); }
		removeAttribute(name) { this.attributes.delete(name); }
		hasAttribute(name) { return this.attributes.has(name); }
		querySelectorAll() { return this.children; }
		querySelector() { return this.children.find(el => !el.disabled && !el.hidden) || null; }
		getClientRects() { return this.hidden ? [] : [{}]; }
		matches() { return Boolean(this.disabled); }
		contains(el) { return el === this || this.children.includes(el); }
		focus() { document.activeElement = this; }
	}
	const trigger = new Element('edit-trigger');
	const close = new Element('close');
	const hidden = new Element('hidden');
	hidden.hidden = true;
	const update = new Element('update');
	const edit = new Element('edit', [close, hidden, update]);
	edit.dataset.loading_window = 'loading';
	const loading = new Element('loading');
	const next = new Element('next', [new Element('next-close')]);
	const sections = [edit, loading, next];
	const overlay = new Element('overlay', sections);
	overlay.querySelector = () => sections.find(el => el.hasAttribute('show-window')) || null;
	const background = new Element('background');
	const previouslyInert = new Element('already-inert');
	previouslyInert.inert = true;
	const body = new Element('body', [background, previouslyInert, overlay]);
	document = {
		body, activeElement: trigger,
		getElementById: id => sections.find(el => el.id === id),
		addEventListener: (type, handler) => {
			if (!listeners.has(type)) listeners.set(type, []);
			listeners.get(type).push(handler);
		},
		querySelector: selector => {
			if (selector === 'body') return body;
			if (selector === '.window') return overlay;
			if (selector === '.window[show-window]') return overlay.hasAttribute('show-window') ? overlay : null;
			if (selector.startsWith('.window > section#')) return document.getElementById(selector.split('#')[1]);
			return null;
		},
		querySelectorAll: selector => selector === '.window > section' ? sections : []
	};
	const ctx = vm.createContext({document, HTMLElement: Element,
		getComputedStyle: () => ({visibility: 'visible'})});
	vm.runInContext(read('frontend/static/js/window.js'), ctx);
	return {
		document, trigger, close, update, edit, loading, next, overlay, background, previouslyInert,
		createElement: id => new Element(id),
		run: code => vm.runInContext(code, ctx),
		key: (key, shiftKey = false) => {
			const event = {key, code: key, shiftKey, prevented: false,
				preventDefault() { this.prevented = true; }, stopPropagation() {}, stopImmediatePropagation() {}};
			body.onkeydown?.(event);
			(listeners.get('keydown') || []).forEach(handler => handler(event));
			return event;
		},
		focusOutside: () => {
			document.activeElement = trigger;
			(listeners.get('focusin') || []).forEach(handler => handler({target: trigger}));
		}
	};
}

test('modal Tab navigation wraps both ways and skips hidden controls', () => {
	const modal = dialogContext();
	modal.run("showWindow('edit')");
	assert.equal(modal.document.activeElement, modal.close);
	assert.equal(modal.key('Tab', true).prevented, true);
	assert.equal(modal.document.activeElement, modal.update);
	assert.equal(modal.key('Tab').prevented, true);
	assert.equal(modal.document.activeElement, modal.close);
	modal.focusOutside();
	assert.equal(modal.document.activeElement, modal.close);
});

test('modal keeps background inert until Escape restores the original trigger', () => {
	const modal = dialogContext();
	modal.run("showWindow('edit')");
	assert.equal(modal.background.inert, true);
	modal.run("showLoadWindow('edit')");
	assert.equal(modal.document.activeElement, modal.loading);
	assert.equal(modal.key('Tab').prevented, true);
	modal.run("showWindow('next')");
	modal.key('Escape');
	assert.equal(modal.overlay.hasAttribute('show-window'), false);
	assert.equal(modal.background.inert, false);
	assert.equal(modal.previouslyInert.inert, true);
	assert.equal(modal.document.activeElement, modal.trigger);
});

test('clearing a library search returns focus to the query input', () => {
	const { element, run } = libraryContext({fetchAPI: async () => ({result: []})});
	const input = element('#search-input');
	let focused = false;
	input.focus = () => { focused = true; };
	input.value = 'Aquaman';
	run("clearSearch('key')");
	assert.equal(input.value, '');
	assert.equal(focused, true);
});

test('issue task progress stays announced on its closed action disclosure', () => {
	const attributes = new Map();
	const summary = {
		setAttribute: (name, value) => attributes.set(name, value),
		removeAttribute: name => attributes.delete(name)
	};
	const icon = {src: 'search.svg', classList: {add() {}, remove() {}}};
	const button = {
		querySelector: () => icon,
		closest: () => ({querySelector: () => summary})
	};
	const ctx = vm.createContext({task_to_button: {
		issue: {button, icon: 'search.svg', loading_icon: 'loading.svg'}
	}});
	const source = read('frontend/static/js/general.js');
	vm.runInContext(source.slice(source.indexOf('function spinButton('), source.indexOf('function fillTaskQueue(')), ctx);
	vm.runInContext("spinButton('issue')", ctx);
	assert.equal(attributes.get('aria-busy'), 'true');
	assert.equal(icon.src, 'loading.svg');
	vm.runInContext("unspinButton('issue')", ctx);
	assert.equal(attributes.has('aria-busy'), false);
	assert.equal(icon.src, 'search.svg');
});

test('modal restores focus within a disclosure after responsive layout hides its trigger', () => {
	const modal = dialogContext();
	const replacement = modal.createElement('visible-disclosure-control');
	modal.trigger.closest = () => ({querySelectorAll: () => [replacement]});
	modal.run("showWindow('edit')");
	modal.trigger.hidden = true;
	modal.run('closeWindow()');
	assert.equal(modal.document.activeElement, replacement);
	assert.equal(modal.background.inert, false);
});

test('modal falls back when a closed disclosure prevents focusing its original control', () => {
	const modal = dialogContext();
	const summary = modal.createElement('visible-summary');
	modal.trigger.closest = () => ({querySelectorAll: () => [summary]});
	modal.run("showWindow('edit')");
	// A closed native details element can retain child rectangles but reject focus.
	modal.trigger.focus = () => {};
	modal.run('closeWindow()');
	assert.equal(modal.document.activeElement, summary);
});

test('Links tab cards follow their download until it finishes', async () => {
	const source = read('frontend/static/js/view_volume.js');
	const slice = source.slice(source.indexOf('// Downloads started from the Links tab'), source.indexOf('function addManualSearch('))
		.replace('const RETRY_GRACE_MS = 30 * 1000;', 'const RETRY_GRACE_MS = 5;');
	const handlers = {};
	const status = { textContent: '', error: false };
	const button = { disabled: false, textContent: 'Download', classList: { contains: c => c === 'sp-link-download' } };
	const entry = {
		dataset: { link: 'https://getcomics.org/a' },
		classList: { toggle() {} },
		querySelector: () => status,
		querySelectorAll: () => [button]
	};
	let reloads = 0;
	const ctx = vm.createContext({
		volume_id: 7,
		seriesData: { awaiting_tagging: [] },
		document: { querySelectorAll: () => [entry] },
		setStatus: (el, text, error) => { el.textContent = text; el.error = error; },
		convertSize: size => `${size} B`,
		loadSeries: () => { reloads++; ctx.seriesData = { awaiting_tagging: [11] }; return Promise.resolve(); },
		socket_ready: Promise.resolve({ on: (name, fn) => { handlers[name] = fn; } }),
		setTimeout, clearTimeout
	});
	vm.runInContext(slice, ctx);
	vm.runInContext("watchLinkDownloads('key')", ctx);
	await new Promise(r => setTimeout(r, 0));

	vm.runInContext("trackLinkDownloads('https://getcomics.org/a', [{id: 1}])", ctx);
	assert.equal(status.textContent, 'Waiting in the queue…');
	assert.equal(button.disabled, true);

	handlers.queue_status({ id: 1, status: 'downloading', size: 100, progress: 42.5 });
	assert.equal(status.textContent, 'Downloading… 42% of 100 B');

	// Mirror fails, the retry from another mirror is picked up by page link
	handlers.queue_status({ id: 1, status: 'failed', size: 100, progress: 0 });
	handlers.queue_ended({ id: 1 });
	handlers.queue_added({ id: 2, volume_id: 7, web_link: 'https://getcomics.org/a', status: 'queued' });
	await new Promise(r => setTimeout(r, 20));
	assert.equal(status.error, false);
	assert.equal(status.textContent, 'Waiting in the queue…');

	handlers.queue_status({ id: 2, status: 'importing', size: 100, progress: 100 });
	handlers.queue_ended({ id: 2 });
	await new Promise(r => setTimeout(r, 0));
	assert.equal(reloads, 1);
	assert.equal(status.textContent, 'Downloaded to the folder to tag.');
	assert.equal(button.textContent, 'Downloaded');
	assert.equal(button.disabled, true);

	// A failure with no other mirror lets the user try again
	vm.runInContext("trackLinkDownloads('https://getcomics.org/b', [{id: 3}])", ctx);
	entry.dataset.link = 'https://getcomics.org/b';
	handlers.queue_status({ id: 3, status: 'failed', size: 0, progress: 0 });
	handlers.queue_ended({ id: 3 });
	await new Promise(r => setTimeout(r, 20));
	assert.equal(status.error, true);
	assert.equal(button.textContent, 'Try again');
	assert.equal(button.disabled, false);
});
