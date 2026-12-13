window.QUASARR_API_KEY = JSON.parse(document.getElementById('browser-key').textContent);

document.addEventListener('DOMContentLoaded', function() {
    const h1 = document.querySelector('h1');
    if (h1) {
        h1.onclick = function() {
            window.location.href = '/';
        };
    }

    if (window.QUASARR_API_KEY) {
        document.querySelectorAll('form[action^="/api"]').forEach(function(form) {
            if (form.querySelector('input[name="apikey"]')) {
                return;
            }

            const input = document.createElement('input');
            input.type = 'hidden';
            input.name = 'apikey';
            input.value = window.QUASARR_API_KEY;
            form.appendChild(input);
        });
    }
});

function quasarrApiFetch(path, options) {
    const requestOptions = options ? { ...options } : {};
    const headers = new Headers(requestOptions.headers || {});

    if (window.QUASARR_API_KEY && !headers.has('X-API-Key')) {
        headers.set('X-API-Key', window.QUASARR_API_KEY);
    }

    requestOptions.headers = headers;
    return fetch(path, requestOptions);
}
function showModal(title, content, buttonsHtml) {
    let overlay = document.getElementById('global-modal-overlay');
    if (!overlay) {
        overlay = document.createElement('div');
        overlay.id = 'global-modal-overlay';
        overlay.className = 'status-modal-overlay';
        overlay.innerHTML = `
            <div class="status-modal">
                <h3 id="global-modal-title"></h3>
                <div id="global-modal-content"></div>
                <div class="btn-row" id="global-modal-buttons"></div>
            </div>
        `;
        document.body.appendChild(overlay);

        overlay.addEventListener('click', function(e) {
            if (e.target === overlay) closeModal();
        });
    }

    document.getElementById('global-modal-title').textContent = title;
    const panel = document.getElementById('global-modal-content');
    if (content instanceof Node) panel.replaceChildren(content);
    else panel.innerHTML = content;

    let btns = buttonsHtml || '<button class="btn-secondary" onclick="closeModal()">Close</button>';
    document.getElementById('global-modal-buttons').innerHTML = btns;

    // Small timeout to allow CSS transition
    requestAnimationFrame(() => {
        overlay.classList.add('active');
    });
}

function closeModal() {
    const overlay = document.getElementById('global-modal-overlay');
    if (overlay) {
        overlay.classList.remove('active');
        setTimeout(() => {
            if (overlay.parentNode) overlay.parentNode.removeChild(overlay);
        }, 200);
    }
}
function showMessage(title, text, buttons) {
    showModal(title, document.createTextNode(text), buttons);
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
