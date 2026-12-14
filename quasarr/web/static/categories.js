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
            showModal('Error', data.message);
        }
    })
    .catch(error => {
        showModal('Error', 'Failed to add category: ' + error.message);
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
            showModal('Error', data.message);
        }
    })
    .catch(error => {
        showModal('Error', 'Failed to add search category: ' + error.message);
    });
}

function editCategory(name, currentMirrors) {
    // Enabled mirrors first, in their saved priority order, then the rest.
    const selected = currentMirrors.filter(m => ALL_HOSTERS.includes(m));
    const unselected = ALL_HOSTERS.filter(h => !selected.includes(h));
    const ordered = selected.concat(unselected);

    const content = uiNode('div');
    const rows = uiNode('div', 'mirrors-sortable');
    rows.id = 'mirrorSortable';
    for (const hoster of ordered) {
        const recommended = TIER1_HOSTERS.includes(hoster);
        const row = uiNode('div', 'mirror-row');
        row.classList.toggle('tier1', recommended);
        const label = uiNode('label', 'mirror-row-label');
        const input = uiNode('input', 'mirror-checkbox');
        input.type = 'checkbox';
        input.value = hoster;
        input.checked = currentMirrors.includes(hoster);
        input.onchange = reflowMirrors;
        label.append(input);
        if (recommended) label.append(uiNode('span', 'mirror-star', '★'));
        label.append(uiNode('span', 'mirror-label', hoster));
        const move = uiNode('span', 'mirror-move');
        for (const [direction, title, symbol] of [[-1, 'Move up', '↑'], [1, 'Move down', '↓']]) {
            const button = uiNode('button', 'mirror-move-btn', symbol);
            button.type = 'button';
            button.title = title;
            button.setAttribute('aria-label', title);
            button.onclick = () => moveMirror(button, direction);
            move.append(button);
        }
        row.append(uiNode('span', 'mirror-rank'), label, move);
        rows.append(row);
    }
    content.append(uiNode('p', 'warning-box', 'If you select mirrors, downloads require at least one of them. Search results stay the same.'),
        uiNode('p', 'mirror-hint', 'Use the arrows to set the order. Quasarr tries the first available mirror. A star marks a recommended mirror.'), rows);
    showModal('Edit Download Category: ' + name, content, [
        modalButton('Cancel'), modalButton('Save', () => performEditCategory(name), 'primary', 'category-confirm')
    ]);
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
    const grid = uiNode('div', 'mirrors-grid');
    HOSTNAMES.forEach(source => {
        if (SUPPORTED_CATEGORIES_PER_SOURCE[source]) {
            const parsedBaseCategoryId = parseInt(baseCategoryId, 10);
            const categoryForFilter = Number.isNaN(parsedBaseCategoryId) ? catId : parsedBaseCategoryId;
            const supportsCategory = SUPPORTED_CATEGORIES_PER_SOURCE[source].includes(categoryForFilter);
            if (!supportsCategory) return; // Skip sources that don't support this category
        }

        const label = uiNode('label', 'mirror-pill');
        const input = uiNode('input', 'search-source-checkbox');
        input.type = 'checkbox';
        input.value = source;
        input.checked = currentSearchSources.includes(source);
        label.classList.toggle('selected', input.checked);
        input.onchange = () => label.classList.toggle('selected', input.checked);
        label.append(input, source.toUpperCase());
        grid.append(label);
    });
    const content = uiNode('div');
    content.append(uiNode('p', 'warning-box', 'Select sites to limit this search. Leave all sites unchecked to search every supported site.'), grid);
    showModal('Edit Search Category: ' + name, content, [
        modalButton('Cancel'), modalButton('Save', () => performEditSearchCategory(catId), 'primary', 'category-confirm')
    ]);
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
            showModal('Error', data.message);
        }
    })
    .catch(error => {
        showModal('Error', 'Failed to update category: ' + error.message);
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
            showModal('Error', data.message);
        }
    })
    .catch(error => {
        showModal('Error', 'Failed to update search category: ' + error.message);
    });
}

function deleteCategory(name) {
    showModal('Delete Category?', uiText('Are you sure you want to delete category "{name}"?', {name: name}),
        [modalButton('Cancel'), modalButton('Delete', () => performDeleteCategory(name), 'danger', 'category-confirm')]
    );
}

function deleteSearchCategory(catId) {
    showModal('Delete Search Category?', uiText('Are you sure you want to delete search category "{name}"?', {name: catId}),
        [modalButton('Cancel'), modalButton('Delete', () => performDeleteSearchCategory(catId), 'danger', 'category-confirm')]
    );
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
            showModal('Error', data.message);
        }
    })
    .catch(error => {
        showModal('Error', 'Failed to delete category: ' + error.message);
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
            showModal('Error', data.message);
        }
    })
    .catch(error => {
        showModal('Error', 'Failed to delete search category: ' + error.message);
    });
}

const categoryActions = {editCategory, editSearchCategory, deleteCategory, deleteSearchCategory};
for (const button of document.querySelectorAll('[data-category-action]')) {
    button.addEventListener('click', () => {
        categoryActions[button.dataset.categoryAction](...JSON.parse(button.dataset.args));
    });
}

document.getElementById('category-add')?.addEventListener('click', addCategory);
document.getElementById('search-category-add')?.addEventListener('click', addSearchCategory);
