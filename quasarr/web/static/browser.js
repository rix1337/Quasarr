const browserKey = JSON.parse(document.getElementById('browser-key').textContent);

document.addEventListener('DOMContentLoaded', function() {
    if (browserKey) {
        document.querySelectorAll('form[action^="/api"]').forEach(function(form) {
            if (form.querySelector('input[name="apikey"]')) {
                return;
            }

            const input = document.createElement('input');
            input.type = 'hidden';
            input.name = 'apikey';
            input.value = browserKey;
            form.appendChild(input);
        });
    }
});

function quasarrApiFetch(path, options) {
    const url = new URL(path, location.href);
    if (url.origin !== location.origin) throw new TypeError('Expected a local Quasarr endpoint');
    const requestOptions = {...options, mode: 'same-origin'};
    const headers = new Headers(requestOptions.headers || {});

    if (browserKey && !headers.has('X-API-Key')) {
        headers.set('X-API-Key', browserKey);
    }

    requestOptions.headers = headers;
    return fetch(url, requestOptions);
}
// Build dialogs from text and DOM nodes. Callers never pass executable markup.
function uiNode(tag, className = '', text = '') {
    const node = document.createElement(tag);
    if (className) node.className = className;
    node.textContent = text;
    return node;
}

function modalButton(text, handler = closeModal, style = 'secondary', id = '') {
    const button = uiNode('button', 'btn-' + style, text);
    if (id) button.id = id;
    button.type = 'button';
    button.addEventListener('click', handler);
    return button;
}

function showModal(title, content, buttons = [modalButton('Close')]) {
    closeModal();
    const dialog = uiNode('dialog', 'status-modal');
    dialog.id = 'global-modal-overlay';
    dialog.setAttribute('aria-labelledby', 'global-modal-title');
    const heading = uiNode('h3', '', title);
    heading.id = 'global-modal-title';
    const panel = uiNode('div');
    panel.id = 'global-modal-content';
    panel.append(content);
    const actions = uiNode('div', 'btn-row');
    actions.id = 'global-modal-buttons';
    actions.append(...buttons);
    dialog.append(heading, panel, actions);
    dialog.onclick = event => {
        if (event.target !== dialog) return;
        const rect = dialog.getBoundingClientRect();
        if (event.clientX < rect.left || event.clientX > rect.right ||
            event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
    };
    dialog.onclose = () => dialog.remove();
    document.body.append(dialog);
    dialog.showModal();
    return dialog;
}

function closeModal() {
    const dialog = document.getElementById('global-modal-overlay');
    if (dialog) {
        dialog.close();
        dialog.remove();
    }
}

function submitBrowserAction(path, title = '') {
    const form = document.createElement('form');
    form.method = 'post';
    form.action = path;
    for (const [name, value] of Object.entries({
        csrf: document.querySelector('meta[name="browser-action"]').content, title
    })) {
        const field = document.createElement('input');
        field.type = 'hidden';
        field.name = name;
        field.value = value;
        form.append(field);
    }
    document.body.append(form);
    form.submit();
}
