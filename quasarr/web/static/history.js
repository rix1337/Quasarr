document.querySelectorAll('.hist-card').forEach(function (card) {
    const {id, history: H, meta: META} = JSON.parse(card.querySelector('script').textContent);
    var W = 800, HT = 260, L = 36, R = 12, T = 10, B = 24;
    var off = {};
    var wrap = document.getElementById(id + "-wrap");
    var svg = document.getElementById(id + "-svg");
    var tip = document.getElementById(id + "-tip");
    var NS = "http://www.w3.org/2000/svg";
    var n = H.days.length;
    var x = function (i) { return L + (W - L - R) * i / (n - 1); };

    const hasData = META.some(([key]) => H.series[key].some(value => value > 0));
    if (!hasData) document.getElementById(id + "-empty").hidden = false;

    function el(name, attrs, parent) {
        var e = document.createElementNS(NS, name);
        for (var k in attrs) e.setAttribute(k, attrs[k]);
        (parent || svg).appendChild(e);
        return e;
    }

    function draw() {
        // viewBox tracks the real pixel width so text stays 11px on phones
        W = Math.max(280, wrap.clientWidth);
        svg.setAttribute("viewBox", "0 0 " + W + " " + HT);
        svg.textContent = "";
        var visible = META.filter(function (m) { return !off[m[0]]; });
        var max = 4;
        visible.forEach(function (m) { max = Math.max(max, Math.max.apply(null, H.series[m[0]])); });
        var step = Math.pow(10, Math.floor(Math.log10(max / 4)));
        [1, 2, 5, 10].some(function (f) { if (step * f * 4 >= max) { step *= f; return true; } });
        var top = step * 4;
        var y = function (v) { return T + (HT - T - B) * (1 - v / top); };

        var defs = el("defs", {});
        for (var g = 0; g <= 4; g++) {
            el("line", {x1: L, x2: W - R, y1: y(g * step), y2: y(g * step), stroke: "currentColor", "stroke-opacity": .12});
            var t = el("text", {x: L - 6, y: y(g * step) + 4, "text-anchor": "end"});
            t.textContent = g * step;
        }
        for (var i = 0; i < n; i += W < 500 ? 7 : 5) {
            var xt = el("text", {x: x(i), y: HT - 6, "text-anchor": "middle"});
            xt.textContent = H.days[i].slice(5);
        }

        visible.forEach(function (m) {
            // null = nothing recorded: break the line instead of inventing values
            var v = H.series[m[0]], lines = [], area = "", d = "", start = -1;
            for (var i = 0; i <= n; i++) {
                if (i < n && v[i] !== null) {
                    if (start < 0) { start = i; d = "M" + x(i) + " " + y(v[i]); }
                    else {
                        var mx = (x(i - 1) + x(i)) / 2;
                        d += "C" + mx + " " + y(v[i - 1]) + " " + mx + " " + y(v[i]) + " " + x(i) + " " + y(v[i]);
                    }
                } else if (start >= 0) {
                    lines.push(d);
                    area += d + "L" + x(i - 1) + " " + y(0) + "L" + x(start) + " " + y(0) + "Z";
                    start = -1;
                }
            }
            var grad = el("linearGradient", {id: id + "-hg-" + m[0], x1: 0, y1: 0, x2: 0, y2: 1}, defs);
            el("stop", {offset: "0%", "stop-color": m[2], "stop-opacity": .28}, grad);
            el("stop", {offset: "100%", "stop-color": m[2], "stop-opacity": 0}, grad);
            el("path", {d: area, fill: "url(#" + id + "-hg-" + m[0] + ")"});
            lines.forEach(function (l) {
                el("path", {d: l, fill: "none", stroke: m[2], "stroke-width": 2, "stroke-linecap": "round"});
            });
        });

        var cursor = el("line", {y1: T, y2: HT - B, stroke: "currentColor", "stroke-opacity": .3, visibility: "hidden"});
        var dots = visible.map(function (m) {
            return el("circle", {r: 4, fill: m[2], style: "stroke:var(--card-bg,#fff)", "stroke-width": 1.5, visibility: "hidden"});
        });

        svg.onpointermove = function (e) {
            var r = svg.getBoundingClientRect();
            var px = (e.clientX - r.left) / r.width * W;
            var i = Math.max(0, Math.min(n - 1, Math.round((px - L) / (W - L - R) * (n - 1))));
            cursor.setAttribute("x1", x(i)); cursor.setAttribute("x2", x(i));
            cursor.setAttribute("visibility", "visible");
            const day = document.createElement('b');
            day.textContent = H.days[i];
            tip.replaceChildren(day);
            visible.forEach(function (m, k) {
                var val = H.series[m[0]][i];
                dots[k].setAttribute("cx", x(i)); dots[k].setAttribute("cy", val === null ? 0 : y(val));
                dots[k].setAttribute("visibility", val === null ? "hidden" : "visible");
                const marker = document.createElement('span');
                marker.style.color = m[2];
                marker.textContent = '●';
                const names = (H.details[m[0]] || [])[i];
                tip.append(document.createElement('br'), marker, ' ', uiMessage(m[1]), ': ',
                    val === null ? uiMessage('No data') : String(val));
                if (names && names.length) tip.append(' (' + names.join(', ') + ')');
            });
            tip.hidden = false;
            var left = x(i) / W * r.width + 12;
            if (left + tip.offsetWidth > r.width) left -= tip.offsetWidth + 24;
            tip.style.left = Math.max(0, left) + "px";
        };
        svg.onpointerleave = function () {
            cursor.setAttribute("visibility", "hidden");
            dots.forEach(function (d) { d.setAttribute("visibility", "hidden"); });
            tip.hidden = true;
        };
    }

    var legend = document.getElementById(id + "-legend");
    META.forEach(function (m) {
        var b = document.createElement("button");
        b.type = "button";
        const swatch = document.createElement('i');
        swatch.style.background = m[2];
        b.append(swatch, uiMessage(m[1]));
        var count = document.createElement("span");
        count.className = "count";
        // Headline per series: distinct sites for series that track host names
        // (a site failing on many days counts once), the current value for the
        // configured-site snapshot, and the window sum for event counts.
        const values = H.series[m[0]];
        const detail = H.details && H.details[m[0]];
        let value;
        if (detail) {
            value = new Set([].concat.apply([], detail)).size;
        } else if (id === "iss") {
            value = values.at(-1);
        } else {
            value = values.reduce((sum, n) => sum + n, 0);
        }
        if (value == null) count.replaceChildren(uiMessage('No data'));
        else count.textContent = value.toLocaleString();
        b.appendChild(count);
        b.setAttribute("aria-pressed", "true");
        b.onclick = function () { b.setAttribute("aria-pressed", String(!!off[m[0]])); off[m[0]] = !off[m[0]]; b.classList.toggle("off", !!off[m[0]]); draw(); };
        legend.appendChild(b);
    });
    draw();
    window.addEventListener("resize", draw);
});
