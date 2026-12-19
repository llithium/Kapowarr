function fillSettings(api_key) {
	fetchAPI('/settings', api_key)
	.then(json => {
		document.querySelector('#downloads-enabled-input').checked = json.result.downloads_enabled;
		document.querySelector('#download-folder-input').value = json.result.download_folder;
		document.querySelector('#tagging-folder-input').value = json.result.tagging_folder || '';
		document.querySelector('#finished-downloads-input').value = json.result.tagging_folder ? 'tagging' : 'library';
		showTaggingFolder();
		document.querySelector('#concurrent-direct-downloads-input').value = json.result.concurrent_direct_downloads;
		document.querySelector('#download-timeout-input').value = ((json.result.failing_download_timeout || 0) / 60) || '';
		document.querySelector('#seeding-handling-input').value = json.result.seeding_handling;
		document.querySelector('#delete-downloads-input').checked = json.result.delete_completed_downloads;
	});
};

function saveSettings(api_key) {
	document.querySelector("#save-button p").innerText = 'Saving';
	document.querySelector('#download-folder-input').classList.remove('error-input');
	document.querySelector('#tagging-folder-input').classList.remove('error-input');
	const tagging = document.querySelector('#finished-downloads-input').value === 'tagging';
	const tagging_folder = tagging ? document.querySelector('#tagging-folder-input').value.trim() : '';
	if (tagging && !tagging_folder) {
		document.querySelector('#tagging-folder-input').classList.add('error-input');
		document.querySelector("#save-button p").innerText = 'Failed';
		return;
	}
	const data = {
		'tagging_folder': tagging_folder,
		'downloads_enabled': document.querySelector('#downloads-enabled-input').checked,
		'download_folder': document.querySelector('#download-folder-input').value,
		'concurrent_direct_downloads': parseInt(document.querySelector('#concurrent-direct-downloads-input').value),
		'failing_download_timeout': parseInt(document.querySelector('#download-timeout-input').value || 0) * 60,
		'seeding_handling': document.querySelector('#seeding-handling-input').value,
		'delete_completed_downloads': document.querySelector('#delete-downloads-input').checked
	};
	sendAPI('PUT', '/settings', api_key, {}, data)
	.then(response => 
		document.querySelector("#save-button p").innerText = 'Saved'
	)
	.catch(e => {
		document.querySelector("#save-button p").innerText = 'Failed';
        e.json().then(e => {
            const tagging_value = document.querySelector('#tagging-folder-input').value.trim();
            if (
                (e.error === "InvalidKeyValue" && e.result.key === "tagging_folder")
                || (e.error === "FolderNotFound" && tagging_value
                    && e.result?.folder === tagging_value)
            )
                document.querySelector('#tagging-folder-input').classList.add('error-input');

            else if (
                e.error === "InvalidKeyValue"
                && e.result.key === "download_folder"
                ||
                e.error === "FolderNotFound"
            )
                document.querySelector('#download-folder-input').classList.add('error-input');

			else
                console.log(e);
        });
	});
};

function showTaggingFolder() {
	const tagging = document.querySelector('#finished-downloads-input').value === 'tagging';
	document.querySelector('#tagging-folder-row').classList.toggle('hidden', !tagging);
};

//
// Empty download folder
//
function emptyFolder(api_key) {
	sendAPI('DELETE', '/activity/folder', api_key)
	.then(response => {
		document.querySelector('#empty-download-folder').innerText = 'Done';
	});
};

// code run on load
usingApiKey()
.then(api_key => {
	fillSettings(api_key);

	document.querySelector('#save-button').onclick = e => saveSettings(api_key);
	document.querySelector('#finished-downloads-input').onchange = showTaggingFolder;
	document.querySelector('#empty-download-folder').onclick = e => emptyFolder(api_key);
});
