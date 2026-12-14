// Only the active setup step is mounted. A normal POST advances the server to the next step.
(() => {
    const next = document.getElementById('nextButton');
    if (next) {
        let seconds = Number(next.dataset.seconds);
        setMessage(next, 'Continue in {seconds} s', {seconds});
        const timer = setInterval(() => {
            if (--seconds > 0) {
                setMessage(next, 'Continue in {seconds} s', {seconds});
                return;
            }
            clearInterval(timer);
            setMessage(next, 'Continue');
            next.disabled = false;
            next.className = 'btn-primary';
        }, 1000);
    }

    if (document.getElementById('reconnectBtn')) {
        async function reconnect() {
            try {
                const response = await fetch('/', {method: 'HEAD', cache: 'no-store'});
                if (response.ok) return location.replace('/');
            } catch {
                // A setup transition may outlive this request.
            }
            setTimeout(reconnect, 750);
        }
        setTimeout(reconnect, 650);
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
            if (form.id === 'credentialsForm' && document.getElementById('fsSubmitBtn')) {
                event.preventDefault();
                showModal('flaresolverr-next Required', 'You must configure flaresolverr-next below or skip login for this site.');
                return;
            }
            if (save.disabled) return event.preventDefault();
            busyButton(save, 'Saving...');
            if (skip) skip.disabled = true;
        };
        if (skip) skip.onclick = async () => {
            const done = busyButton(skip, 'Skipping...');
            save.disabled = true;
            try {
                const response = await quasarrApiFetch(form.action + '/skip', {method: 'POST'});
                if (response.ok) return location.assign('/skip-success');
                showModal('Error', skip.dataset.skip);
            } catch {
                showModal('Error', 'Quasarr did not answer');
            }
            done();
            save.disabled = false;
        };
    }
})();
