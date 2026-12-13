const { ALL_HOSTERS, TIER1_HOSTERS, HOSTNAMES, SUPPORTED_CATEGORIES_PER_SOURCE } =
    JSON.parse(document.getElementById('categories-config').textContent);


function addCategory() {
    const nameInput = document.getElementById('newCategoryName');
    const name = nameInput.value.trim();

    if (!name) return;

    quasarrApiFetch('/api/categories', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: name })
    })
    .then(response => response.json())
    .then(data => {
        if (data.success) {
            window.location.reload();
        } else {
            showMessage('Error', data.message);
        }
    })
    .catch(error => {
        showMessage('Error', 'Failed to add category: ' + error.message);
    });
}

function addSearchCategory() {
    const baseSelect = document.getElementById('newSearchCategoryBase');
    const baseType = baseSelect.value;

    if (!baseType) return;

    quasarrApiFetch('/api/categories_search', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ base_type: baseType })
    })
    .then(response => response.json())
    .then(data => {
        if (data.success) {
            window.location.reload();
        } else {
            showMessage('Error', data.message);
        }
    })
    .catch(error => {
        showMessage('Error', 'Failed to add search category: ' + error.message);
    });
}

function editCategory(name, currentMirrors) {
    // Enabled mirrors first, in their saved priority order, then the rest.
    const selected = currentMirrors.filter(m => ALL_HOSTERS.includes(m));
    const unselected = ALL_HOSTERS.filter(h => !selected.includes(h));
    const ordered = selected.concat(unselected);

    let rows = '';
    ordered.forEach(hoster => {
        const isChecked = currentMirrors.includes(hoster);
        const isTier1 = TIER1_HOSTERS.includes(hoster);
        const tierClass = isTier1 ? 'tier1' : '';
        const selectedClass = isChecked ? 'selected' : '';
        const star = isTier1 ? '<span class="mirror-star">⭐</span>' : '';

        rows += '<div class="mirror-row ' + tierClass + ' ' + selectedClass + '">' +
                '<span class="mirror-rank"></span>' +
                '<label class="mirror-row-label">' +
                '<input type="checkbox" class="mirror-checkbox" value="' + hoster + '" ' + (isChecked ? 'checked' : '') + ' onchange="reflowMirrors()">' +
                star +
                '<span class="mirror-label">' + hoster + '</span>' +
                '</label>' +
                '<span class="mirror-move">' +
                '<button type="button" class="mirror-move-btn" onclick="moveMirror(this, -1)" aria-label="Move up" title="Move up">⬆️</button>' +
                '<button type="button" class="mirror-move-btn" onclick="moveMirror(this, 1)" aria-label="Move down" title="Move down">⬇️</button>' +
                '</span>' +
                '</div>';
    });

    const content = '<div class="warning-box">' +
                    '<strong>⚠️ Heads up:</strong> the mirror-whitelist only affects downloads, not search. ' +
                    'If you enable specific mirrors, a release must include one of them or its download fails.' +
                    '</div>' +
                    '<p class="mirror-hint">' +
                    'Tap a mirror to enable it. Enabled mirrors move to the top and form a priority list. ' +
                    'The topmost found mirror is auto-decrypted. Use ⬆️ / ⬇️ to reorder. ⭐ marks recommended mirrors.' +
                    '</p>' +
                    '<div class="mirrors-sortable" id="mirrorSortable">' +
                    rows +
                    '</div>';

    showModal('Edit Download Category: ' + name, content,
        '<button class="btn-secondary" onclick="closeModal()">Cancel</button>' +
        '<button class="btn-primary" id="category-confirm">Save</button>'
    );
    document.getElementById('category-confirm').onclick = () => performEditCategory(name);
    reflowMirrors();
}

function reflowMirrors() {
    const parent = document.getElementById('mirrorSortable');
    if (!parent) return;
    const rows = Array.from(parent.children);
    const isOn = row => row.querySelector('.mirror-checkbox').checked;
    // Stable partition: enabled rows on top (keep their order), disabled below.
    const enabled = rows.filter(isOn);
    const disabled = rows.filter(row => !isOn(row));
    enabled.concat(disabled).forEach(row => parent.appendChild(row));
    rows.forEach(row => row.classList.toggle('selected', isOn(row)));
    enabled.forEach((row, i) => {
        row.querySelector('.mirror-rank').textContent = (i + 1);
    });
    disabled.forEach(row => {
        row.querySelector('.mirror-rank').textContent = '';
    });
}

function moveMirror(btn, dir) {
    const row = btn.closest('.mirror-row');
    if (!row) return;
    // Step one position, staying inside the enabled (ranked) group.
    const sibling = dir < 0 ? row.previousElementSibling : row.nextElementSibling;
    if (!sibling || !sibling.querySelector('.mirror-checkbox').checked) return;
    if (dir < 0) {
        row.parentNode.insertBefore(row, sibling);
    } else {
        row.parentNode.insertBefore(sibling, row);
    }
    reflowMirrors();
}

function editSearchCategory(catId, name, currentSearchSources, baseCategoryId) {
    let searchPills = '';
    HOSTNAMES.forEach(source => {
        if (SUPPORTED_CATEGORIES_PER_SOURCE[source]) {
            const parsedBaseCategoryId = parseInt(baseCategoryId, 10);
            const categoryForFilter = Number.isNaN(parsedBaseCategoryId) ? catId : parsedBaseCategoryId;
            const supportsCategory = SUPPORTED_CATEGORIES_PER_SOURCE[source].includes(categoryForFilter);
            if (!supportsCategory) return; // Skip sources that don't support this category
        }

        const isChecked = currentSearchSources.includes(source);
        const selectedClass = isChecked ? 'selected' : '';

        searchPills += '<label class="mirror-pill ' + selectedClass + '" onclick="this.classList.toggle(\'selected\')">' +
                 '<input type="checkbox" class="search-source-checkbox" value="' + source + '" ' + (isChecked ? 'checked' : '') + ' onchange="this.parentElement.classList.toggle(\'selected\', this.checked)">' +
                 source.toUpperCase() +
                 '</label>';
    });

    const content = '<h4>Hostname-Whitelist:</h4>' +
                    '<div class="warning-box">' +
                    '<strong>⚠️ Warning:</strong><br>This affects search results.<br>' +
                    'If specific hostnames are set, only these will be searched.' +
                    '</div>' +
                    '<div class="mirrors-grid">' +
                    searchPills +
                    '</div>';

    showModal('Edit Search Category: ' + name, content,
        '<button class="btn-secondary" onclick="closeModal()">Cancel</button>' +
        '<button class="btn-primary" id="category-confirm">Save</button>'
    );
    document.getElementById('category-confirm').onclick = () => performEditSearchCategory(catId);
}

function performEditCategory(name) {
    const selectedMirrors = [];
    document.querySelectorAll('.mirror-checkbox:checked').forEach(cb => {
        selectedMirrors.push(cb.value);
    });

    closeModal();

    quasarrApiFetch('/api/categories/' + name + '/mirrors', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mirrors: selectedMirrors })
    })
    .then(response => response.json())
    .then(data => {
        if (data.success) {
            window.location.reload();
        } else {
            showMessage('Error', data.message);
        }
    })
    .catch(error => {
        showMessage('Error', 'Failed to update category: ' + error.message);
    });
}

function performEditSearchCategory(catId) {
    const selectedSearchSources = [];
    document.querySelectorAll('.search-source-checkbox:checked').forEach(cb => {
        selectedSearchSources.push(cb.value);
    });

    closeModal();

    quasarrApiFetch('/api/categories_search/' + catId + '/search_sources', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ search_sources: selectedSearchSources })
    })
    .then(response => response.json())
    .then(data => {
        if (data.success) {
            window.location.reload();
        } else {
            showMessage('Error', data.message);
        }
    })
    .catch(error => {
        showMessage('Error', 'Failed to update search category: ' + error.message);
    });
}

function deleteCategory(name) {
    showMessage('Delete Category?', uiText('Are you sure you want to delete category "{name}"?', {name: name}),
        '<button class="btn-secondary" onclick="closeModal()">Cancel</button>' +
        '<button class="btn-danger" id="category-confirm">Delete</button>'
    );
    document.getElementById('category-confirm').onclick = () => performDeleteCategory(name);
}

function deleteSearchCategory(catId) {
    showMessage('Delete Search Category?', uiText('Are you sure you want to delete search category "{name}"?', {name: catId}),
        '<button class="btn-secondary" onclick="closeModal()">Cancel</button>' +
        '<button class="btn-danger" id="category-confirm">Delete</button>'
    );
    document.getElementById('category-confirm').onclick = () => performDeleteSearchCategory(catId);
}

function performDeleteCategory(name) {
    closeModal();
    quasarrApiFetch('/api/categories/' + name, {
        method: 'DELETE'
    })
    .then(response => response.json())
    .then(data => {
        if (data.success) {
            window.location.reload();
        } else {
            showMessage('Error', data.message);
        }
    })
    .catch(error => {
        showMessage('Error', 'Failed to delete category: ' + error.message);
    });
}

function performDeleteSearchCategory(catId) {
    closeModal();
    quasarrApiFetch('/api/categories_search/' + catId, {
        method: 'DELETE'
    })
    .then(response => response.json())
    .then(data => {
        if (data.success) {
            window.location.reload();
        } else {
            showMessage('Error', data.message);
        }
    })
    .catch(error => {
        showMessage('Error', 'Failed to delete search category: ' + error.message);
    });
}

const categoryActions = {editCategory, editSearchCategory, deleteCategory, deleteSearchCategory};
for (const button of document.querySelectorAll('[data-category-action]')) {
    button.addEventListener('click', () => {
        categoryActions[button.dataset.categoryAction](...JSON.parse(button.dataset.args));
    });
}
