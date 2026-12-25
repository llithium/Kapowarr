const SearchEls = {
	pre_build: {
		search_entry: document.querySelector('.pre-build-els .search-entry')
	},
	search_bar: {
		bar: document.querySelector('.search-bar'),
		cancel: document.querySelector('#search-cancel-button'),
		input: document.querySelector('#search-input')
	},
	search_results: document.querySelector('#search-results'),
	result_count: document.querySelector('#result-count'),
	sort: document.querySelector('#sort-results'),
	page: document.querySelector('main.add-page'),
	panel: {
		empty: document.querySelector('#add-empty'),
		close: document.querySelector('#close-panel'),
		meta: document.querySelector('#add-meta'),
		cv_link: document.querySelector('#add-cv'),
		status: document.querySelector('#add-status')
	},
	msgs: {
		blocked: document.querySelector('#search-blocked'),
		failed: document.querySelector('#search-failed'),
		rate_limited: document.querySelector('#search-rate-limited'),
		unreachable: document.querySelector('#search-unreachable'),
		empty: document.querySelector('#search-empty'),
		explain: document.querySelector('#search-explain'),
		loading: document.querySelector('#search-loading')
	},
	filters: {
		translations: document.querySelector('#filter-translations'),
		publisher: document.querySelector('#filter-publisher'),
		volume_number: document.querySelector('#filter-volume-number'),
		year: document.querySelector('#filter-year'),
		issue_count: document.querySelector('#filter-issue-count')
	},
	window: {
		form: document.querySelector('#add-form'),
		title: document.querySelector('#add-window h2'),
		cover: document.querySelector('#add-cover'),
		cv_input: document.querySelector('#comicvine-input'),
		auto_download_input: document.querySelector('#auto-download-input'),
		root_folder_input: document.querySelector('#rootfolder-input'),
		volume_folder_input: document.querySelector('#volumefolder-input'),
        special_state_input: document.querySelector('#specialoverride-input'),
		auto_search_input: document.querySelector('#auto-search-input'),
		submit: document.querySelector('#add-volume')
	}
};

//
// Searching
//
function addAlreadyAdded(entry, id) {
	entry.onclick = e => window.location.href = `${url_base}/volumes/${id}`;
	entry.classList.add('is-added');
	entry.title = 'Already in your library. Open the series.';
	entry.querySelector('.entry-added').classList.remove('hidden');
};

function plainText(html) {
	// Comic Vine descriptions are HTML. Show them as plain text so that
	// their images and links don't load inside the result list.
	if (!html)
		return '';
	const doc = new DOMParser().parseFromString(html, 'text/html');
	return (doc.body.textContent || '').replace(/\s+/g, ' ').trim();
};

function addTag(container, text, className='') {
	const tag = document.createElement('span');
	tag.innerText = text;
	if (className)
		tag.className = className;
	container.appendChild(tag);
	return tag;
};

// How well a result fits, as rated by the server
const match_groups = {
	exact: 'Title matches',
	close: 'Similar titles',
	foreign: 'Foreign editions',
	loose: 'Other results from Comic Vine'
};

const sort_orders = {
	year_new: (a, b) => (b.dataset._year || 0) - (a.dataset._year || 0),
	year_old: (a, b) => (a.dataset._year || 9999) - (b.dataset._year || 9999),
	issues: (a, b) => b.dataset._issue_count - a.dataset._issue_count
};

function clearResults() {
	SearchEls.search_results
		.querySelectorAll('button.search-entry, .result-group')
		.forEach(e => e.remove());
	closePanel(true);
};

function sortResults() {
	const entries = [
		...SearchEls.search_results.querySelectorAll('button.search-entry')
	].sort((a, b) => a.dataset._rank - b.dataset._rank);
	SearchEls.search_results
		.querySelectorAll('.result-group')
		.forEach(e => e.remove());

	const order = sort_orders[SearchEls.sort.value];
	if (order) {
		entries.sort(order);
		SearchEls.search_results.append(...entries);
		return;
	};

	// Best match first, with a heading above each group. A single group
	// doesn't need one, unless it only has results that don't fit.
	const matches = new Set(entries.map(e => e.dataset._match));
	const show_headings = matches.size > 1 || !matches.has('exact');
	let current_match = null;
	entries.forEach(entry => {
		const match = entry.dataset._match;
		if (show_headings && match !== current_match) {
			const heading = document.createElement('h2');
			heading.className = 'result-group';
			heading.dataset.match = match;
			heading.innerText = match_groups[match];
			SearchEls.search_results.appendChild(heading);
		};
		current_match = match;
		SearchEls.search_results.appendChild(entry);
	});
};

// Fill a filter with the values that are in the results, and how often. It is
// hidden when there is nothing to choose.
function fillFilter(select, all_text, values, getText=(v => v)) {
	const counts = new Map();
	values.forEach(v => counts.set(v, (counts.get(v) || 0) + 1));

	select.innerHTML = '';
	select.appendChild(new Option(all_text, '', true, true));
	counts.forEach((count, value) =>
		select.appendChild(new Option(`${getText(value)} (${count})`, value))
	);
	select.classList.toggle('hidden', counts.size < 2);
};

function fillFilters(results) {
	fillFilter(
		SearchEls.filters.publisher,
		'All publishers',
		results
			.map(r => r.publisher || 'none')
			.sort((a, b) => a.localeCompare(b)),
		p => p === 'none' ? 'Publisher unknown' : p
	);
	fillFilter(
		SearchEls.filters.year,
		'All years',
		results
			.map(r => r.year ?? 'none')
			.sort((a, b) => (b === 'none' ? 0 : b) - (a === 'none' ? 0 : a)),
		y => y === 'none' ? 'Year unknown' : y
	);
	fillFilter(
		SearchEls.filters.volume_number,
		'Any volume',
		results.map(r => r.volume_number).sort((a, b) => a - b),
		v => `Volume ${v}`
	);
};

function buildResults(results, api_key) {
	clearResults();

	results.forEach((result, rank) => {
		const entry = SearchEls.pre_build.search_entry.cloneNode(true);
		entry.dataset.title =
		entry.ariaLabel =
			result.year !== null
            ? `${result.title} (${result.year})`
            : result.title;
		entry.dataset.cover = result.cover_link;
		entry.dataset.comicvine_id = result.comicvine_id;
		entry.dataset._rank = rank;
		entry.dataset._match = result.match || 'exact';
		entry.dataset._translated = result.translated;
		entry.dataset._title = result.title;
		entry.dataset._year = result.year || '';
		entry.dataset._volume_number = result.volume_number;
		entry.dataset._publisher = result.publisher || '';
		entry.dataset._issue_count = result.issue_count;
		entry.dataset.site_url = result.site_url || '';

		// Only allow adding volume if it isn't already added
		if (result.already_added === null)
			entry.onclick = e => showAddWindow(result.comicvine_id, api_key);

		if (result.cover_link)
			entry.querySelector('.entry-cover').src = result.cover_link;

		const title = entry.querySelector('h2');
		title.innerText = result.title;

		if (result.year !== null) {
			const year = document.createElement("span");
			year.className = 'entry-year';
			year.innerText = ` (${result.year})`;
			title.appendChild(year);
		};

		if (result.already_added !== null)
			addAlreadyAdded(entry, result.already_added);

		const tags = entry.querySelector('.entry-tags');
		addTag(tags, result.publisher || 'Publisher unknown', 'entry-publisher');
		if (result.volume_number > 1)
			// Comic Vine often doesn't say, in which case it is 1
			addTag(tags, `Volume ${result.volume_number}`);
		addTag(tags, result.issue_count === 1 ? '1 issue' : `${result.issue_count} issues`);
		if (result.translated)
			addTag(tags, 'Foreign edition');

		const aliases = entry.querySelector('.entry-aliases');
		if (result.aliases.length)
			aliases.innerText = 'Also known as ' + result.aliases.slice(0, 3).join(', ')
				+ (result.aliases.length > 3 ? '…' : '');
		else
			aliases.remove();

		const description = plainText(result.description);
		const description_el = entry.querySelector('.entry-description');
		if (description)
			description_el.innerText = description;
		else
			description_el.remove();

		SearchEls.search_results.appendChild(entry);
	});

	fillFilters(results);
	processURLFilters();
	applyFilters();
};

let search_request = 0;

function search(reset_url_params=true) {
	if (!SearchEls.msgs.blocked.classList.contains('hidden'))
		return;

	const query = SearchEls.search_bar.input.value.trim();
	if (!query)
		return;
	const request = ++search_request;

	SearchEls.search_bar.input.blur();

	hide([
		SearchEls.msgs.empty,
		SearchEls.msgs.explain,
		SearchEls.msgs.failed,
		SearchEls.msgs.rate_limited,
		SearchEls.msgs.unreachable,
		SearchEls.search_results
	], [
		SearchEls.msgs.loading
	]);

    if (reset_url_params)
        emptyParams();

    usingApiKey().then(api_key => {
		fetchAPI('/volumes/search', api_key, {query: query})
		.then(json => {
			// Ignore the answer to an earlier search
			if (request !== search_request)
				return;

			buildResults(json.result, api_key);

			if (!SearchEls.search_results.querySelector('button.search-entry'))
				hide([SearchEls.msgs.loading], [SearchEls.msgs.empty]);
			else
				hide([SearchEls.msgs.loading], [SearchEls.search_results]);
		})
		.catch(e => {
			if (request !== search_request)
				return;

			if (e.status === 400)
				hide([SearchEls.msgs.loading], [SearchEls.msgs.failed]);
			else if (e.status === 509)
				hide([SearchEls.msgs.loading], [SearchEls.msgs.rate_limited]);
			else
				hide([SearchEls.msgs.loading], [SearchEls.msgs.unreachable]);
		});
	});
};

function clearSearch(e) {
	search_request++;
	hide([
		SearchEls.search_results,
		SearchEls.msgs.empty,
		SearchEls.msgs.failed,
		SearchEls.msgs.loading,
		SearchEls.msgs.rate_limited,
		SearchEls.msgs.unreachable
	], [
		SearchEls.msgs.explain
	]);
	clearResults();
	SearchEls.search_bar.input.value = '';
	SearchEls.search_bar.input.focus();
    setURLParams();
};

function applyFilters() {
	const translation = SearchEls.filters.translations.value,
		year = SearchEls.filters.year.value,
		min_issues = parseInt(SearchEls.filters.issue_count.value || 0),
		volume_number = SearchEls.filters.volume_number.value,
		publisher = SearchEls.filters.publisher.value;

	setLocalStorage({'translated_filter': translation});

	const entries = [
		...SearchEls.search_results.querySelectorAll('button.search-entry')
	];
	const shown = entries.filter(({dataset}) =>
		(translation !== 'only-english' || dataset._translated === 'false')
		&& (!year || (dataset._year || 'none') === year)
		&& Number(dataset._issue_count) >= min_issues
		&& (!volume_number || dataset._volume_number === volume_number)
		&& (!publisher || (dataset._publisher || 'none') === publisher)
	);
	hide(entries, shown);

	// A heading without results below it is confusing
	const shown_matches = new Set(shown.map(e => e.dataset._match));
	SearchEls.search_results.querySelectorAll('.result-group').forEach(e =>
		e.classList.toggle('hidden', !shown_matches.has(e.dataset.match))
	);

	SearchEls.result_count.innerText =
		shown.length === entries.length
		? `${entries.length} ${entries.length === 1 ? 'result' : 'results'}`
		: `${shown.length} of ${entries.length} results`;

    setURLParams();
};

//
// URL params
//
function emptyParams() {
    history.pushState(
        {}, "",
        window.location.origin + window.location.pathname
    );
};

function setURLParams() {
    const params = new URLSearchParams();

    if (SearchEls.search_bar.input.value === "") {
        emptyParams();
        return;
    };

    if (SearchEls.search_bar.input.value)
        params.set('q', SearchEls.search_bar.input.value);
    if (SearchEls.filters.translations.value)
        params.set('t', SearchEls.filters.translations.value);
    if (SearchEls.filters.year.value)
        params.set('y', SearchEls.filters.year.value);
    if (SearchEls.filters.issue_count.value)
        params.set('i', SearchEls.filters.issue_count.value);
    if (SearchEls.filters.volume_number.value)
        params.set('v', SearchEls.filters.volume_number.value);
    if (SearchEls.filters.publisher.value)
        params.set('p', SearchEls.filters.publisher.value);
    if (SearchEls.sort.value !== 'match')
        params.set('s', SearchEls.sort.value);

    history.pushState({}, "", `?${params.toString()}`);
};

function processURLParams() {
    const params = new URLSearchParams(window.location.search);

    const query = params.get('q');
    if ((query || null) === null)
        return;
    SearchEls.search_bar.input.value = query;

    search(reset_url_params=false);
};

function processURLFilters() {
	const params = new URLSearchParams(window.location.search);

	Object.entries({
		t: SearchEls.filters.translations,
		y: SearchEls.filters.year,
		i: SearchEls.filters.issue_count,
		v: SearchEls.filters.volume_number,
		p: SearchEls.filters.publisher,
		s: SearchEls.sort
	}).forEach(([key, select]) => {
		const value = params.get(key);
		// The value can be missing in the results of today
		if ([...select.options].some(o => o.value === value))
			select.value = value;
	});
	sortResults();
};

//
// Adding
//
function fillRootFolderInput(api_key) {
	fetchAPI('/rootfolder', api_key)
	.then(json => {
		if (json.result.length)
			json.result.forEach(folder => {
				const option = document.createElement('option');
				option.value = folder.id;
				option.innerText = folder.folder;
				SearchEls.window.root_folder_input.appendChild(option);
			});
		else
			hide([], [SearchEls.msgs.blocked]);
	});
};

function openPanel() {
	SearchEls.page.classList.add('panel-open');
};

function closePanel(clear=false) {
	SearchEls.page.classList.remove('panel-open');
	if (!clear)
		return;
	SearchEls.search_results
		.querySelectorAll('button.search-entry[aria-pressed="true"]')
		.forEach(e => e.setAttribute('aria-pressed', 'false'));
	hide([SearchEls.window.form.parentElement], [SearchEls.panel.empty]);
};

function setAddStatus(text, error=false) {
	SearchEls.panel.status.innerText = text;
	SearchEls.panel.status.classList.toggle('error', error);
};

function showAddWindow(comicvine_id, api_key) {
	const entry = document.querySelector(
		`button.search-entry[data-comicvine_id="${comicvine_id}"]`
	);
	const volume_data = entry.dataset;

	SearchEls.search_results
		.querySelectorAll('button.search-entry[aria-pressed="true"]')
		.forEach(e => e.setAttribute('aria-pressed', 'false'));
	entry.setAttribute('aria-pressed', 'true');

	SearchEls.window.submit.disabled = false;
	SearchEls.window.submit.innerText = 'Add to library';
	setAddStatus('');

	SearchEls.window.title.innerText = volume_data.title;
	SearchEls.window.cover.src = volume_data.cover;
	SearchEls.window.cv_input.value = comicvine_id;
	SearchEls.panel.meta.innerText = [
		volume_data._publisher || 'Publisher unknown',
		volume_data._issue_count === '1' ? '1 issue' : `${volume_data._issue_count} issues`
	].join(' · ');
	SearchEls.panel.cv_link.href = volume_data.site_url;
	SearchEls.panel.cv_link.classList.toggle('hidden', !volume_data.site_url);
    SearchEls.window.special_state_input.value = "auto";

	SearchEls.window.auto_download_input.value = 'off';
	SearchEls.window.auto_search_input.checked = false;

	// The suggested folder follows the naming settings
	SearchEls.window.volume_folder_input.value = '';
	SearchEls.window.volume_folder_input.placeholder = 'Working out the folder name…';
	const body = {
		'comicvine_id': volume_data.comicvine_id,
		'title': volume_data._title,
		'year': volume_data._year || null,
		'volume_number': volume_data._volume_number,
		'publisher': volume_data._publisher || null
	};
	sendAPI('POST', '/volumes/search', api_key, {}, body)
	.then(response => response.json())
	.then(json => {
		if (SearchEls.window.cv_input.value !== String(comicvine_id))
			return;
		volume_data._volume_folder = json.result.folder;
		SearchEls.window.volume_folder_input.value = json.result.folder;
		SearchEls.window.volume_folder_input.placeholder = '';
	});

	hide([SearchEls.panel.empty], [SearchEls.window.form.parentElement]);
	openPanel();
};

function addVolume() {
	const volume_folder = SearchEls.window.volume_folder_input.value;

	const data = {
		'comicvine_id': parseInt(SearchEls.window.cv_input.value),
		'root_folder_id': parseInt(SearchEls.window.root_folder_input.value),
		'auto_download': SearchEls.window.auto_download_input.value,
		'volume_folder': '',
        'special_version': SearchEls.window.special_state_input.value || null,
		'auto_search': SearchEls.window.auto_search_input.checked
	};
	const entry = document.querySelector(
		`button.search-entry[data-comicvine_id="${data.comicvine_id}"]`
	);
	if (
		volume_folder !== ''
		&& volume_folder !== entry.dataset._volume_folder
	) {
		// Custom volume folder
		data.volume_folder = volume_folder;
	};

	SearchEls.window.submit.disabled = true;
	SearchEls.window.submit.innerText = 'Adding…';
	setAddStatus('');

	usingApiKey()
	.then(api_key => {
		sendAPI('POST', '/volumes', api_key, {}, data)
		.then(response => response.json())
		.then(json => {
			addAlreadyAdded(entry, json.result.id);
			SearchEls.window.submit.innerText = 'Added';
			SearchEls.panel.status.classList.remove('error');
			SearchEls.panel.status.innerText = 'Added to your library. ';
			const open = document.createElement('a');
			open.href = `${url_base}/volumes/${json.result.id}`;
			open.innerText = 'Open series';
			SearchEls.panel.status.appendChild(open);
		})
		.catch(e => {
			SearchEls.window.submit.disabled = false;
			SearchEls.window.submit.innerText = 'Add to library';
			if (e.status === 509)
				setAddStatus('Comic Vine rate limit reached. Try again in a little while.', true);
			else if (e.status === 400)
				setAddStatus('The Comic Vine API key is invalid.', true);
			else if (e.status === 503)
				setAddStatus('Comic Vine could not be reached. Check your internet connection and try again.', true);
			else
				setAddStatus('Could not add this series. Please try again.', true);
		});
	});
};

// code run on load
usingApiKey()
.then(api_key => fillRootFolderInput(api_key));

SearchEls.search_bar.cancel.onclick = clearSearch;
SearchEls.window.form.onsubmit = e => {
	e.preventDefault();
	addVolume();
};
SearchEls.panel.close.onclick = e => closePanel();
document.addEventListener('keydown', e => {
	if (e.key === 'Escape' && SearchEls.page.classList.contains('panel-open'))
		closePanel();
});
SearchEls.search_bar.bar.action = 'javascript:search();';

SearchEls.filters.translations.onchange =
SearchEls.filters.publisher.onchange =
SearchEls.filters.volume_number.onchange =
SearchEls.filters.year.onchange =
SearchEls.filters.issue_count.onchange =
	e => applyFilters();
SearchEls.sort.onchange = e => {
	sortResults();
	applyFilters();
};

const translated_filter = getLocalStorage('translated_filter')['translated_filter'];
SearchEls.filters.translations
    .querySelector(`option[value="${translated_filter}"]`)
    .setAttribute('selected', '');

processURLParams();
