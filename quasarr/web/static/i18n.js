/* Translate interface copy only. Form values, API payloads and preview documents
   stay in their original language, including when a draft is open. */
(() => {
    // Catalogs follow the release tag the page put on this script's URL.
    const assetVersion = new URL(document.currentScript?.src || location.href, location.href).searchParams.get('v');
    const bindings = new WeakMap();
    let dictionary = {};
    function format(key, values = {}) {
        const pattern = Object.hasOwn(dictionary, key) ? dictionary[key] : key;
        return pattern.replace(/\{(\w+)\}/g, (token, field) => {
            if (!Object.hasOwn(values, field)) return token;
            const value = values[field];
            // a value that is itself a message follows the page language too
            if (value && typeof value === 'object' && !Array.isArray(value) && typeof value.key === 'string') return format(value.key, value.values || {});
            // relative times are worded when shown, so a language switch rewords them too
            if (value && typeof value === 'object' && typeof value.relative === 'number') return new Intl.RelativeTimeFormat(document.documentElement.lang || undefined, {numeric: 'auto'}).format(value.relative, value.unit);
            if (field === 'category' && Object.hasOwn(dictionary, value)) return dictionary[value];
            if (field === 'operation' && Object.hasOwn(dictionary, value)) return dictionary[value];
            if (field === 'categories') return new Intl.ListFormat(document.documentElement.lang).format(value.map(name => format(name)));
            if (field === 'language') return new Intl.DisplayNames(document.documentElement.lang, {type: 'language'}).of(value);
            return value;
        });
    }
    function bind(element, key, values) {
        const render = () => {
            const text = format(key, values);
            if (element.textContent !== text) element.textContent = text;
        };
        bindings.set(element, render);
        element.setAttribute('data-message', '');
        render();
        return element;
    }
    window.uiText = format;
    window.uiMessage = (key, values) => bind(document.createElement('span'), key, values);
    window.setMessage = bind;

    const originals = new WeakMap();
    let language = 'en';
    const skip = 'script,style,pre,code,textarea,iframe,[translate=no],.package-name,.modal-package-name,.site-title,.site-host,#download-release,#w-device,option:not([value]),[contenteditable]';
    const copy = '[data-message],.site-status,.chip,.form-note,.summary-line,.timeout-slow-mode-value,#global-modal-title,#global-modal-content,.modal-warning,.category-mirrors,.summary dd[data-option],button,summary,h1,h2,h3,h4,label,p,a,dt,legend,th,option,small,strong,b,.note,.hint,.action-label,.status-line,.notification-toggle-header,.notification-toggle-label,.alert,.slow-warning,.empty-state,.modal-title,.modal-content,.wizard-lead,.feed-row > span,.stat-subtitle,.field-name,.preview-bar span,.alert span,.stats-container,.summary dd[data-label],.summary dd[data-feed],.preview-bar,.site-actions,.sites-lead,.sample-row span,[data-ui]';
    function translate(value) {
        const text = value.trim().replace(/\s+/g,' ');
        if (!text || language === 'en') return value;
        const prefix = text.match(/^[^\p{L}\p{N}]+/u)?.[0] || '';
        const phrase = text.slice(prefix.length);
        const category = phrase.match(/^(Movies|TV shows|Music|Books)(: .*| \(.*\))$/);
        if (category && dictionary[category[1]]) return value.replace(category[1],dictionary[category[1]]);
        const template = phrase.match(/^(?:Use the |The )([A-Z]{2})(?: (?:template|reader)| (?:template|reader) already reads it)$/);
        if (template) {
            const pattern = dictionary[phrase.replace(template[1], '{id}')];
            if (pattern) return pattern.replace('{id}', template[1]);
        }
        const edit = phrase.match(/^(Edit (?:Download|Search) Category:) (.+)$/);
        if (edit) return format(edit[1] + ' {name}', {name:edit[2]});
        const direct = Object.hasOwn(dictionary, phrase) && dictionary[phrase];
        if (direct) return value.replace(value.trim(), () => prefix + direct);
        for (const suffix of ['sites working','connected','disconnected']) {
            if (phrase.endsWith(' ' + suffix) && dictionary[suffix])
                return value.replace(new RegExp(suffix + '\\s*$'), dictionary[suffix]);
        }
        return value;
    }
    function update(node, property, read, write) {
        const current = read();
        if (!current) return;
        const record = originals.get(node) || {};
        const previous = record[property];
        const source = previous && current === previous.shown ? previous.source : current;
        const shown = translate(source);
        if (shown !== current) write(shown);
        record[property] = {source, shown};
        originals.set(node, record);
    }
    function localize(root) {
        if (root.nodeType === Node.TEXT_NODE) root = root.parentElement;
        if (!root || root.nodeType !== Node.ELEMENT_NODE || root.closest(skip)) return;
        for (const element of [root, ...root.querySelectorAll(copy + ',[title],[placeholder],[aria-label],[alt]')]) {
            if (element.closest(skip)) continue;
            if (bindings.has(element)) {
                bindings.get(element)();
                continue;
            }
            for (const attr of ['title','placeholder','aria-label','alt']) {
                if (element.hasAttribute(attr)) update(element, attr, () => element.getAttribute(attr), s => element.setAttribute(attr, s));
            }
            if (!element.matches(copy)) continue;
            for (const child of element.childNodes) {
                if (child.nodeType === Node.TEXT_NODE) update(child, 'text', () => child.data, s => { child.data = s; });
            }
        }
    }
    // Keep the original text nodes and their translation records while work is pending.
    window.busyButton = (button, label) => {
        const children = [...button.childNodes];
        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
        button.replaceChildren(uiMessage(label));
        return () => {
            button.disabled = false;
            button.removeAttribute('aria-busy');
            button.replaceChildren(...children);
            localize(button);
        };
    };

    // Start the request in the document head, alongside the page assets.
    const key = 'quasarr.ui.language';
    const supported = document.currentScript.dataset.languages.split(' ');
    let preferred;
    try { preferred = localStorage.getItem(key); } catch {}
    const browser = navigator.languages.map(value => value.split('-')[0]).find(code => supported.includes(code));
    const initial = supported.includes(preferred) ? preferred : browser || 'en';
    const firstCatalog = loadCatalog(initial);
    async function loadCatalog(code) {
        if (code !== 'en') {
            try {
                const response = await fetch('/static/i18n/' + code + '.json' + (assetVersion ? '?v=' + encodeURIComponent(assetVersion) : ''));
                if (response.ok) return {code, catalog: await response.json()};
            } catch {}
        }
        return {code: 'en', catalog: {}};
    }

    document.addEventListener('DOMContentLoaded', init);
    function init() {
        const picker = document.getElementById('ui-language');
        // Status lines the server sends as a catalog key and its values.
        for (const element of document.querySelectorAll('[data-msg]')) {
            bind(element, element.dataset.msg, JSON.parse(element.dataset.values || '{}'));
        }
        let revision = 0;
        const observer = new MutationObserver(changes => {
            for (const change of changes) {
                if (change.type !== 'childList') localize(change.target);
                else for (const node of change.addedNodes) localize(node);
            }
        });
        async function select(request) {
            const id = ++revision;
            const {code, catalog} = await request;
            if (id !== revision) return;
            observer.disconnect();
            language = code;
            dictionary = catalog;
            document.documentElement.lang = picker.value = code;
            localize(document.body);
            picker.setAttribute('aria-label', dictionary['Interface language'] || 'Interface language');
            if (code !== 'en') observer.observe(document.body, {subtree:true, childList:true, characterData:true,
                attributes:true, attributeFilter:['title','aria-label','placeholder']});
        }
        select(firstCatalog);
        picker.addEventListener('change', () => {
            try { localStorage.setItem(key, picker.value); } catch {}
            select(loadCatalog(picker.value));
        });
    }
})();
