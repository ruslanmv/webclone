// WebClone "Copy this screen" bookmarklet: the screen's structure as text, for phones (no
// extensions there). Lists the URL path, headings and every visible control with its label and
// state (checked, selected, pressed, disabled, a slider's range). Never a typed value, never
// cookies or storage. Shows the text selected in a box: copy it, paste it into the chat.
(function () {
    var vis = function (e) {
        return e.checkVisibility ? e.checkVisibility({ visibilityProperty: true }) : !!e.offsetParent;
    };
    var clean = function (t) {
        return (t || '').replace(/\s+/g, ' ').trim().slice(0, 70);
    };
    var out = ['# ' + location.host + location.pathname, ''];
    document.querySelectorAll('h1,h2,h3,[role=heading]').forEach(function (h) {
        if (vis(h) && clean(h.innerText)) out.push('## ' + clean(h.innerText));
    });
    var seen = {};
    var q = 'button,a[href],[role=button],[role=tab],[role=radio],[role=option],[role=checkbox],' +
        '[role=switch],[role=slider],label,input,select';
    document.querySelectorAll(q).forEach(function (e) {
        if (!vis(e)) return;
        var tag = e.tagName.toLowerCase();
        var type = (e.getAttribute('type') || '').toLowerCase();
        if (type === 'password' || type === 'hidden') return;
        var l = e.getAttribute('aria-label') || '';
        if (!l && tag === 'input' && e.labels && e.labels[0]) l = e.labels[0].innerText;
        if (!l && tag !== 'input' && tag !== 'select') l = e.innerText;
        if (!l) {
            var i = e.querySelector && e.querySelector('img[alt]');
            if (i) l = i.alt;
        }
        if (!l) l = e.getAttribute('placeholder') || e.getAttribute('name') || '';
        l = clean(l).replace(/[\w.+-]+@[\w-]+(\.[\w-]+)+/g, '[email]');
        var k = e.getAttribute('role') || (tag === 'input' ? type || 'text' : tag);
        var s = [];
        if (e.disabled) s.push('disabled');
        if (e.checked || e.getAttribute('aria-checked') === 'true') s.push('checked');
        if (e.getAttribute('aria-selected') === 'true' || e.selected) s.push('selected');
        if (e.getAttribute('aria-pressed') === 'true') s.push('pressed');
        if (type === 'range') s.push('range ' + e.min + '-' + e.max);
        if (k === 'slider' && e.getAttribute('aria-valuemin'))
            s.push('range ' + e.getAttribute('aria-valuemin') + '-' + e.getAttribute('aria-valuemax'));
        var line = '- ' + k + ': ' + l + (s.length ? ' [' + s.join(',') + ']' : '');
        if (!l && !s.length) return;
        if (seen[line]) return;
        seen[line] = 1;
        out.push(line);
    });
    var text = out.join('\n');
    var box = document.createElement('div');
    box.style.cssText = 'position:fixed;inset:8px;z-index:2147483647;background:#111;color:#fff;' +
        'border:2px solid #f0466f;border-radius:12px;padding:10px;display:flex;flex-direction:column;gap:8px;font:14px sans-serif';
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.readOnly = true;
    ta.style.cssText = 'flex:1;background:#1a1a20;color:#fff;border:0;font:12px monospace';
    var row = document.createElement('div');
    row.style.cssText = 'display:flex;gap:8px';
    var mk = function (label, fn) {
        var b = document.createElement('button');
        b.textContent = label;
        b.style.cssText = 'flex:1;min-height:44px;border:0;border-radius:10px;background:#f0466f;color:#fff;font-weight:700';
        b.onclick = fn;
        row.appendChild(b);
        return b;
    };
    var copy = mk('Copy', function () {
        ta.select();
        try {
            navigator.clipboard.writeText(text).then(function () { copy.textContent = 'Copied'; });
        } catch (x) {
            document.execCommand('copy');
            copy.textContent = 'Copied';
        }
    });
    mk('Close', function () { box.remove(); });
    box.appendChild(row);
    box.appendChild(ta);
    document.body.appendChild(box);
    ta.focus();
    ta.select();
})();
