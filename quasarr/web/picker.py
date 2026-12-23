"""One open entry beside the list of all entries, for CAPTCHA packages, sites and downloaders."""

from html import escape

from quasarr.web import icon


def picker(ident, title, entries, note=""):
    """`entries` are (address, content, current). The current one is not a link."""
    rows = []
    for address, content, current in entries:
        if current:
            rows.append(f'<li><span aria-current="true">{content}</span></li>')
        else:
            rows.append(
                f'<li><a href="{escape(address)}">{content}{icon("next")}</a></li>'
            )
    return f"""
        <section class="picker" id="{ident}" tabindex="-1">
            <h3><span data-ui>{escape(title)}</span>{f" <span>{note}</span>" if note else ""}</h3>
            <ol>{"".join(rows)}</ol>
        </section>"""


_DOWNLOADERS = (("jdownloader", "JDownloader"), ("haul", "Haul"), ("pyload", "pyLoad"))


def downloader_picker(name, content, address, selected=None):
    """The form of one downloader beside the list of all of them."""
    entries = []
    for key, title in _DOWNLOADERS:
        used = " <small data-ui>In use</small>" if key == selected else ""
        entries.append(
            (
                address.format(key),
                f'<span class="picker-name"><span translate="no">{title}</span>{used}</span>',
                key == name,
            )
        )
    return f"""
        <div class="picker-layout">
            <div class="picker-main">
                <div class="picker-head">
                    <h3 translate="no">{dict(_DOWNLOADERS)[name]}</h3>
                    <a class="picker-jump" href="#downloaders" data-ui>Switch downloader</a>
                </div>
                {content}
            </div>
            {picker("downloaders", "Downloaders", entries)}
        </div>"""
