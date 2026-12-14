// Only Sites has login forms. During onboarding the settings pages are unavailable.
function renderSiteRequirements(target, sites, onboarding) {
    const groups = [
        ['FlareSolverr', 'Set up FlareSolverr', 'fsUrl'],
        ['Radarr', 'Set up Radarr for movies', 'radarrUrl'],
        ['Sonarr', 'Set up Sonarr for TV shows', 'sonarrUrl'],
        ['Radarr or Sonarr', 'Set up either Radarr or Sonarr', 'arrDetails'],
        ['Login', 'Sign in to this site', '']
    ];
    const list = uiNode('ul');
    for (const [requirement, label, field] of groups) {
        const affected = sites.filter(site => site.missing.includes(requirement));
        if (!affected.length) continue;
        const add = (namesToShow, href) => {
            const row = uiNode('li');
            const action = uiMessage(label);
            if (href) {
                const link = document.createElement('a');
                link.href = href;
                link.append(action);
                row.append(link);
            } else row.append(action);
            const names = uiNode('strong', '', namesToShow.join(', '));
            names.translate = false;
            row.append(names);
            list.append(row);
        };
        if (field) {
            add(affected.map(site => site.name), onboarding ? '' : '/#' + field);
        } else {
            for (const site of affected) add([site.name], (onboarding ? '/' : '/hostnames') + '#login-' + encodeURIComponent(site.key));
        }
    }
    target.hidden = !list.childElementCount;
    target.replaceChildren();
    if (target.hidden) return;
    const heading = uiNode('h3');
    heading.append(uiMessage('Site setup incomplete'));
    const reason = uiNode('p');
    reason.append(uiMessage(onboarding
        ? 'Continue to set up the missing services. You can sign in to a site here.'
        : 'These sites cannot work properly until you finish setup.'));
    target.append(heading, reason, list);
}
