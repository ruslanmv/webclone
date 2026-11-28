// WebClone "Capture this tab". One click sends the screen the person is looking at to their own
// WebClone receiver on 127.0.0.1, which cleans it and saves it as a capture.
//
// What it can touch, and why that is enough: `activeTab` grants this tab only, only after the
// click, so the extension reads no other tab and no site in the background. It never reads
// cookies or storage, never clicks or navigates, and sends nothing anywhere but 127.0.0.1.

const $ = (id) => document.getElementById(id);
const status = (text) => ($('status').textContent = text);

// Runs inside the page. Serialises what the person sees: a clone of the document in which
// (1) elements not rendered on screen carry `hidden` (inactive tabs, closed menus), and
// (2) live choice state becomes attributes (`checked`, `selected`), because a clicked radio
// changes a property, not the HTML. Values are not copied; the receiver removes them anyway.
function snapshot() {
    const live = [...document.documentElement.querySelectorAll('*')];
    const copy = document.documentElement.cloneNode(true);
    const twin = [...copy.querySelectorAll('*')];
    if (live.length !== twin.length) return { error: 'The page changed while capturing; try again.' };
    for (let i = 0; i < live.length; i++) {
        const el = live[i];
        const out = twin[i];
        if (el.closest('head')) continue;
        const shown = el.checkVisibility
            ? el.checkVisibility({ visibilityProperty: true, opacityProperty: true })
            : el.getClientRects().length > 0;
        if (!shown && !(el.parentElement && out.parentElement && out.parentElement.hasAttribute('hidden')))
            out.setAttribute('hidden', '');
        if (el instanceof HTMLInputElement && (el.type === 'radio' || el.type === 'checkbox'))
            el.checked ? out.setAttribute('checked', '') : out.removeAttribute('checked');
        if (el instanceof HTMLOptionElement)
            el.selected ? out.setAttribute('selected', '') : out.removeAttribute('selected');
    }
    return { html: '<!DOCTYPE html>' + copy.outerHTML, title: document.title };
}

async function settings() {
    const s = await chrome.storage.local.get({ token: '', port: 8766 });
    return { token: String(s.token || ''), port: Number(s.port) || 8766 };
}

async function capture() {
    const { token, port } = await settings();
    if (!token) {
        $('setup').open = true;
        return status('Paste the pairing code the receiver printed, then Save.');
    }
    $('capture').disabled = true;
    status('Capturing…');
    try {
        const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
        const [result] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: snapshot });
        const page = result && result.result;
        if (!page || page.error) throw new Error((page && page.error) || 'This page cannot be captured.');
        const response = await fetch(`http://127.0.0.1:${port}/capture`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-WebClone-Token': token },
            body: JSON.stringify({ html: page.html, label: $('label').value || page.title }),
        });
        const body = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(body.error || `Receiver answered ${response.status}.`);
        status(`Saved as ${body.capture_id}.`);
        $('label').value = '';
    } catch (error) {
        status(
            error instanceof TypeError
                ? `No receiver on port ${port}. Start webclone-capture-receiver.`
                : String(error.message || error),
        );
    } finally {
        $('capture').disabled = false;
    }
}

$('capture').addEventListener('click', capture);
$('label').addEventListener('keydown', (e) => e.key === 'Enter' && capture());
$('save').addEventListener('click', async () => {
    await chrome.storage.local.set({ token: $('token').value.trim(), port: Number($('port').value) || 8766 });
    $('setup').open = false;
    status('Saved.');
});
settings().then(({ token, port }) => {
    $('token').value = token;
    $('port').value = port;
    if (!token) $('setup').open = true;
});
