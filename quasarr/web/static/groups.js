// Shared by Settings and Sites: inline "Saved" feedback and the undo toast.
window.Groups = (() => {
    let noteTimer = new WeakMap();
    // state: 'success', 'error' or '' for a neutral message; the text may be a catalog key.
    function note(element, state, key, values) {
        if (!element) return;
        clearTimeout(noteTimer.get(element));
        if (state) element.dataset.state = state; else delete element.dataset.state;
        setMessage(element, key || '', values);
    }
    // "Saved" fades after two seconds.
    function saved(element) {
        note(element, 'success', 'Saved');
        if (element) noteTimer.set(element, setTimeout(() => note(element, '', ''), 2000));
    }
    // One persistent live region, there from page load: text put into a region that already exists
    // is announced; a region created together with its text often is not.
    let live;
    function liveRegion() {
        if (live && live.isConnected) return live;
        live = document.createElement('div');
        live.id = 'groups-live';
        live.className = 'sr-only';
        live.setAttribute('role', 'status');
        live.setAttribute('aria-live', 'polite');
        live.setAttribute('data-never-inert', '');
        document.body.append(live);
        return live;
    }
    if (document.body) liveRegion(); else document.addEventListener('DOMContentLoaded', liveRegion);

    // The only undo toast of the app. It stays while the pointer or the keyboard is on it.
    // options.focus moves focus to Undo (a keyboard action); options.returnFocus is where focus
    // goes when the toast leaves with focus inside it; options.onHide runs then instead.
    let toastTimer, announceTimer, pressTimer, options = {}, pressed = false;
    function box() {
        let element = document.getElementById('undo-toast');
        if (element) return element;
        element = document.createElement('div');
        element.id = 'undo-toast';
        element.className = 'undo-toast';
        element.setAttribute('data-never-inert', '');
        element.hidden = true;
        element.append(document.createElement('span'), document.createElement('button'));
        element.lastChild.type = 'button';
        document.body.append(element);
        // Safari moves no focus to a pressed button and drops the old one: a press on the toast
        // still counts as the focus being in it, so the focus can go back where it belongs
        element.addEventListener('pointerdown', () => { clearTimeout(pressTimer); pressed = true; });
        // a press that ends anywhere, or is cancelled, no longer counts once Safari is done with it;
        // one timer, so an earlier tap cannot end a press that is still held
        const release = () => { if (pressed) { clearTimeout(pressTimer); pressTimer = setTimeout(() => { pressed = false; }, 300); } };
        document.addEventListener('pointerup', release, true);
        document.addEventListener('pointercancel', release, true);
        element.addEventListener('mouseenter', () => clearTimeout(toastTimer));
        element.addEventListener('focusin', () => clearTimeout(toastTimer));
        element.addEventListener('mouseleave', () => { if (!element.hidden && !element.contains(document.activeElement)) arm(); });
        element.addEventListener('focusout', () => { if (!element.hidden && !element.matches(':hover')) arm(); });
        return element;
    }
    function arm() {
        clearTimeout(toastTimer);
        const element = box();
        if (element.contains(document.activeElement) || element.matches(':hover')) return;
        toastTimer = setTimeout(hide, 8000);
    }
    function hide() {
        const element = box();
        clearTimeout(toastTimer);
        const active = document.activeElement;
        const had = element.contains(active) || (pressed && (!active || active === document.body));
        // a gone toast says nothing more, not even when the language changes
        clearTimeout(announceTimer);
        liveRegion().textContent = '';
        pressed = false;
        element.hidden = true;
        if (!had) return;
        const target = options.returnFocus;
        if (options.onHide) options.onHide();
        else if (target && target.isConnected && !target.closest('[hidden]')) target.focus({preventScroll: true});
    }
    // What the toast says now: one message, or several that arrived while it was showing. Undo
    // takes back all of them, newest first, so no way back is lost to a later message.
    let items = [];
    function render() {
        const element = box();
        const [text, undo] = element.children;
        // up to four messages are read out; more than that is a count, and Undo still takes back all of them
        const said = items.length > 4 ? [{key: '{count} changes', values: {count: items.length}}] : items;
        const parts = [];
        said.forEach((item, index) => {
            if (index) parts.push(' · ');
            parts.push(uiMessage(item.key, item.values));
        });
        text.replaceChildren(...parts);
        setMessage(undo, 'Undo');
        undo.hidden = !items.some(item => item.onUndo);
        // emptied first and filled a moment later, so a repeated message is read out again
        const region = liveRegion();
        region.textContent = '';
        clearTimeout(announceTimer);
        announceTimer = setTimeout(() => region.replaceChildren(...said.flatMap((item, index) => (index ? [' · '] : []).concat(uiMessage(item.key, item.values)))), 60);
    }
    async function undoAll() {
        const list = items.slice().reverse();
        hide();
        items = [];
        const failed = [];
        for (const item of list) {
            if (!item.onUndo) continue;
            const name = item.values && item.values.name;
            try {
                const result = await item.onUndo();
                if (result === false || (result && result.error)) failed.push({name, reason: (result && result.error) || uiText('unknown error')});
            } catch (error) {
                failed.push({name, reason: error.message});
            }
        }
        // a way back that did not work is said, with what it was for, not lost
        if (failed.length === 1 && failed[0].name) toast('Undo failed for {name}: {reason}', failed[0], null);
        else if (failed.length) toast('Undo failed: {reason}', {reason: failed.map(f => (f.name ? f.name + ': ' : '') + f.reason).join('; ')}, null);
    }
    function toast(key, values, onUndo, settings) {
        const element = box();
        const [, undo] = element.children;
        // a message merged into a showing toast keeps where its focus goes back to
        options = settings || (element.hidden ? {} : options);
        // a sheet can make the page inert; the way back from what it just did stays reachable
        element.inert = false;
        items = element.hidden ? [] : items;
        items.push({key, values, onUndo});
        render();
        undo.onclick = undoAll;
        element.hidden = false;
        if (onUndo && options.focus) undo.focus({preventScroll: true});
        arm();
    }
    // a click with no pointer (Enter or Space on a button) has detail 0
    const byKeyboard = event => Boolean(event) && event.detail === 0;

    // Every switch says what it is and whether it is on.
    function syncSwitch(input) {
        if (!input.matches('.switch input')) return;
        input.setAttribute('role', 'switch');
        input.setAttribute('aria-checked', String(input.checked));
    }
    document.addEventListener('change', event => syncSwitch(event.target), true);
    document.addEventListener('DOMContentLoaded', () => document.querySelectorAll('.switch input').forEach(syncSwitch));
    // Code that sets a switch also tells the page.
    function setSwitch(input, on) {
        input.checked = on;
        syncSwitch(input);
    }

    // Saves for a group of switches. Each change asks for a save of everything as it stands then;
    // one runs at a time and only the newest answer counts. When it fails, every switch goes back
    // to what the server last confirmed, not to the opposite of what was clicked.
    // read() gives the state, post(state) resolves {ok, message}, restore(confirmed, message) puts it back.
    // initial, when given, is what the server has now; without it the state on screen counts as confirmed.
    function autosave(read, post, restore, done, initial) {
        let confirmed = arguments.length > 4 ? initial : read(), running = false, dirty = false;
        async function run() {
            if (running) { dirty = true; return; }
            running = true;
            let result;
            do {
                dirty = false;
                const state = read();
                try { result = await post(state); } catch (error) { result = {ok: false, message: error.message}; }
                if (result.ok) confirmed = state;
            } while (dirty);
            running = false;
            if (!result.ok) restore(confirmed, result.message);
            else done(confirmed);
        }
        return run;
    }
    return {note, saved, toast, hide, byKeyboard, setSwitch, autosave};
})();
