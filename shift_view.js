// Only the number or the dedicated OFD date cell may open a card.
async (query) => {
    const onPage = () => location.origin + location.pathname.replace(/\/+$/, "") === query.url;
    if (!onPage()) return {};
    const clean = s => s.replace(/\s+/g, " ").trim();
    const visible = el => el.checkVisibility({visibilityProperty: true, opacityProperty: true}) &&
        !el.closest('[aria-hidden="true"], [hidden], [inert]');
    const text = el => clean(el.innerText || "");
    const cards = "dialog, [role=dialog], .controls-Popup, .controls-SlidingPanel, .OFDShift-Dialog__container";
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
    const safe = cell => onPage() && !cell.closest(controls) && !cell.querySelector(controls) &&
        !Array.from(document.querySelectorAll(cards)).some(visible);
    async function select() {
        // The current OFD grid renders rows with display:contents and omits
        // register, company and number. A date is only a candidate for inspection.
        const dates = Array.from(document.querySelectorAll(query.dateCell)).filter(visible);
        if (dates.length) {
            if (!query.date.startsWith("20")) return {};
            const matches = dates.filter(el => text(el) === query.shortDay);
            if (matches.length > 1) return {ambiguousDate: true};
            if (matches.length !== 1 || !safe(matches[0])) return {};
            matches[0].click();
            return {ofd: true};
        }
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
        if (!safe(cell)) return {};
        cell.click();
        return {opened: id};
    }

    function ofdCard(root) {
        const one = selector => {
            const found = Array.from(root.querySelectorAll(selector)).filter(visible);
            return found.length === 1 ? found[0] : null;
        };
        const company = one(".OFDShift-Dialog__headerCompanyLink");
        const divider = one(".OFDShift-Dialog__kkmCompanySplitter");
        const register = divider?.previousElementSibling;
        const label = one(".OFDShift-Dialog-mainTab__number");
        const body = one(".rtl_RetailShiftCard");
        if (!company || !register || !visible(register) || !label || !body) return null;
        const id = number(label);
        const heading = text(label.parentElement).match(/(?:^|\s)Смена (\d{1,2}) ([а-яё]{3})\.?['’](\d{2})(?=\s|№|$)/i);
        if (!id || !heading || Number(heading[1]) !== Number(query.day.slice(0, 2)) ||
            heading[2].toLowerCase() !== query.month || heading[3] !== query.shortDay.slice(-2) ||
            text(company) !== clean(query.organization) || text(register) !== clean(query.register) ||
            (query.shift_number && query.shift_number !== id)) return {opened: true};
        const pairs = [];
        for (const field of nodes(body)) {
            if (field.childElementCount || field.closest(controls + ",.controls-DecoratorMoney")) continue;
            const row = field.parentElement?.parentElement?.parentElement;
            if (!row || !body.contains(row) || row.children.length !== 3 || !row.children[1].contains(field)) continue;
            const amounts = Array.from(row.children[2].querySelectorAll(".controls-DecoratorMoney")).filter(visible);
            if (amounts.length === 1) pairs.push([text(field), text(amounts[0])]);
        }
        return pairs.length ? {opened: id, card: {pairs, state: null}} : null;
    }

    const selection = await select();
    if (!selection.opened && !selection.ofd) return selection;
    let panel;
    for (let attempt = 0; attempt < 100 && onPage(); attempt++) {
        await new Promise(resolve => setTimeout(resolve, 150));
        if (!onPage()) return {};
        if (selection.ofd) {
            const roots = Array.from(document.querySelectorAll(".OFDShift-Dialog__container")).filter(visible);
            if (roots.length > 1) return {};
            const result = roots.length && ofdCard(roots[0]);
            if (result) return result;
            continue;
        }
        const dialogs = Array.from(document.querySelectorAll(cards)).filter(visible);
        const panels = dialogs.filter(el => !dialogs.some(other => el !== other && el.contains(other)));
        if (panels.length === 1 && /смена\s*(?:№|#)?\s*\d+/i.test(text(panels[0]))) {
            panel = panels[0];
            break;
        }
    }
    if (!panel || identify(panel)?.id !== selection.opened) return {opened: true};
    const fields = nodes(panel).filter(el => !el.closest(controls));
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
    return {...selection, card: {pairs, state}};
}
