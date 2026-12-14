// Select a shift by its rendered identifiers. Only the number cell may open a card.
async (query) => {
    const clean = s => s.replace(/\s+/g, " ").trim();
    const visible = el => el.checkVisibility({visibilityProperty: true, opacityProperty: true}) &&
        !el.closest('[aria-hidden="true"], [hidden], [inert]');
    const text = el => clean(el.innerText || "");
    const cards = "dialog, [role=dialog], .controls-Popup, .controls-SlidingPanel";
    const controls = 'a, button, [role=button], input, select, textarea, [contenteditable=true], [role=menuitem]';
    const number = el => {
        const match = text(el).match(/^(?:(?:кассовая )?смена\s*(?:№|#)?|№)\s*(\d{1,16})$/i);
        return match?.[1];
    };
    const nodes = root => Array.from(root.querySelectorAll("*")).filter(visible);
    function identify(root, activeOrg) {
        const fields = nodes(root);
        const values = new Set(fields.map(text));
        const org = clean(query.organization);
        const register = clean(query.register);
        const matches = (value, title) => values.has(value) || values.has(title + ": " + value);
        const atDay = matches(query.day, "Дата") || values.has(query.date) ||
            [...values].some(v => v.startsWith(query.day + " ") && /^\d\d?:\d\d$/.test(v.slice(11)));
        if ((!matches(org, "Организация") && activeOrg !== org) || !matches(register, "Касса") || !atDay) return null;
        const labels = fields.filter(el => number(el));
        if (new Set(labels.map(number)).size !== 1) return null;
        const cell = labels.at(-1);
        return {cell, id: number(cell), key: root.getAttribute("item-key")};
    }

    function matchingRows() {
        const filters = Array.from(document.querySelectorAll(
            '[role=combobox][aria-label="Организация"], select[aria-label="Организация"]')).filter(visible);
        const active = filters.length === 1 ? filters[0] : null;
        const org = active && clean(active.selectedOptions?.[0]?.label ?? active.value ?? text(active));
        const rows = Array.from(document.querySelectorAll('[data-qa="row"], tr, [role=row]')).filter(visible);
        return rows.map(row => identify(row, org)).filter(hit => hit && (!query.shift_number || hit.id === query.shift_number));
    }

    function scrollParent() {
        const row = Array.from(document.querySelectorAll('[data-qa="row"], tr:has(td), [role=row]')).find(visible);
        for (let el = row?.parentElement; el; el = el.parentElement) {
            if (/auto|scroll/.test(getComputedStyle(el).overflowY) && el.scrollHeight > el.clientHeight + 1) return el;
        }
        return null;
    }

    const paint = () => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done())));
    async function select() {
        const scroll = scrollParent();
        const seen = new Map();
        if (scroll) scroll.scrollTop = 0;
        for (let step = 0; ; step++) {
            if (step >= 150 || (scroll && !scroll.isConnected)) return {};
            await paint();
            const found = matchingRows();
            if (new Set(found.map(hit => hit.id)).size !== found.length) return {};
            for (const {id, key} of found) {
                if (seen.has(id) && seen.get(id).key !== key) return {};
                seen.set(id, {key, top: scroll?.scrollTop});
            }
            if (!scroll || scroll.scrollTop + scroll.clientHeight >= scroll.scrollHeight - 1) break;
            scroll.scrollTop += Math.max(1, Math.floor(scroll.clientHeight * 0.8));
        }
        if (!seen.size) return {};
        if (seen.size > 1) return {choices: [...seen.keys()]};
        const [[id, position]] = seen;
        if (scroll) {
            scroll.scrollTop = position.top;
            await paint();
        }
        const found = matchingRows();
        if (found.length !== 1 || found[0].id !== id || found[0].key !== position.key) return {};
        const cell = found[0].cell;
        if (cell.closest(controls) || cell.querySelector(controls) || Array.from(document.querySelectorAll(cards)).some(visible)) return {};
        cell.click();
        return {opened: id};
    }

    const dialogs = Array.from(document.querySelectorAll(cards)).filter(visible);
    if (!query.card) {
        if (dialogs.length) return {};
        return select();
    }

    const panels = dialogs.filter(el => !dialogs.some(other => el !== other && el.contains(other)));
    if (panels.length !== 1 || identify(panels[0])?.id !== query.card) return null;
    const fields = nodes(panels[0]).filter(el => !el.closest(controls));
    const pairs = [];
    let state = null;
    for (const field of fields) {
        const value = text(field);
        if (/^Смена открыта$/i.test(value)) state = "open";
        if (/^Смена закрыта$/i.test(value)) state = "closed";
        const children = Array.from(field.children).filter(visible);
        if (children.length === 2 && !children.some(el => el.matches(controls))) {
            pairs.push([text(children[0]).replace(/:$/, ""), text(children[1])]);
        } else if (!children.length && value.includes(": ")) {
            const at = value.indexOf(": ");
            pairs.push([value.slice(0, at), value.slice(at + 2)]);
        }
    }
    return {pairs, state};
}
