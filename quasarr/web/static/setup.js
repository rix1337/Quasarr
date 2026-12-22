// Only the active setup step is mounted. A normal POST advances the server to the next step.
(() => {
    const address = document.getElementById('advertised-address');
    if (address && !address.value) address.value = window.location.origin;

    const next = document.getElementById('nextButton');
    if (next) {
        showCountdown(next, Number(next.dataset.seconds), () => {
            setMessage(next, 'Continue');
            next.disabled = false;
            next.className = 'btn-primary';
        });
    }

    async function reconnect() {
        try {
            const response = await fetch('/', {method: 'HEAD', cache: 'no-store'});
            if (response.ok) return location.replace('/');
        } catch {
            // A setup transition may outlive this request.
        }
        setTimeout(reconnect, 750);
    }
    if (document.getElementById('reconnectBtn')) setTimeout(reconnect, 650);

    // Stay on the form, so a failed check keeps what was entered without the server echoing it.
    async function submitInPlace(form, save) {
        const done = busyButton(save, 'Saving...');
        try {
            const response = await quasarrApiFetch(form.action, {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(Object.fromEntries(new FormData(form)))
            });
            // Another tab already finished this step.
            if (response.status === 404) return location.replace('/');
            const result = await response.json();
            // The button stays busy until the next step answers.
            if (result.success) return setTimeout(reconnect, 650);
            showModal('Error', result.message || 'Could not save');
        } catch {
            showModal('Error', 'Quasarr did not answer');
        }
        done();
    }

    const verify = document.getElementById('verifyForm');
    if (verify) verify.onsubmit = async event => {
        event.preventDefault();
        const button = document.getElementById('verifyButton');
        if (button.disabled) return;
        const done = busyButton(button, 'Verifying...');
        const user = verify.elements.user.value;
        const pass = verify.elements.pass.value;
        try {
            const response = await quasarrApiFetch(verify.action, {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({user, pass})
            });
            const result = await response.json();
            if (user !== verify.elements.user.value || pass !== verify.elements.pass.value) return;
            if (!result.success) return showModal('Error', 'Error! Please check your Credentials.');
            const form = document.getElementById('deviceForm');
            form.elements.device.replaceChildren(...result.devices.map(device => new Option(device, device)));
            form.elements.user.value = user;
            form.elements.pass.value = pass;
            button.hidden = true;
            form.hidden = false;
            form.elements.device.focus();
            verify.oninput = () => {
                button.hidden = false;
                form.hidden = true;
            };
        } catch {
            showModal('Error', 'Quasarr did not answer');
        } finally {
            done();
        }
    };

    for (const form of document.querySelectorAll('form[data-setup]')) {
        const save = form.querySelector('button[type=submit]');
        const skip = form.querySelector('[data-skip]');
        form.onsubmit = event => {
            if (save.disabled) return event.preventDefault();
            if ('retry' in form.dataset) {
                event.preventDefault();
                return submitInPlace(form, save);
            }
            busyButton(save, 'Saving...');
            if (skip) skip.disabled = true;
        };
        if (skip) skip.onclick = async () => {
            const done = busyButton(skip, 'Skipping...');
            save.disabled = true;
            try {
                const response = await quasarrApiFetch(form.action + '/skip', {method: 'POST'});
                if (response.ok) return location.assign('/skip-success');
                if (response.status === 409) return location.replace('/');
                showModal('Error', skip.dataset.skip);
            } catch {
                showModal('Error', 'Quasarr did not answer');
            }
            done();
            save.disabled = false;
        };
    }
})();
