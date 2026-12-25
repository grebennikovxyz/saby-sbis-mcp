// Read each rendered viewport before Saby reuses its virtual table rows.
async ({kind, url, ready, as_of}) => {
    // A day is a parent row. The next two numeric columns after the turnovers
    // are transaction counts, and expanded accounts are already in the total.
    if (kind === "statements") {
        if (location.origin + location.pathname.replace(/\/+$/, "") !== url) return [];
        const visible = node => node.getClientRects().length && getComputedStyle(node).visibility === "visible";
        const dates = [...document.querySelectorAll(ready)].filter(visible);
        const grid = dates[0]?.closest(".controls-Grid");
        if (!grid || dates.some(node => node.closest(".controls-Grid") !== grid)) return [];
        const header = grid.querySelector(".controls-GridReact__header");
        const titles = Array.from(header?.children || [], cell => cell.innerText.trim());
        const expected = ["", "", "На утро", "Приход", "", "Расход", "", "Остаток", ""];
        if (titles.length !== expected.length || titles.some((title, i) => title !== expected[i])) return [];
        const days = [];
        for (const node of dates) {
            const row = node.closest('[data-qa="row"]');
            const key = row?.getAttribute("item-key");
            const match = /^d(20\d\d)-(\d\d)-(\d\d)#o\d+$/.exec(key);
            if (!match || node.innerText.trim() !== match[3] + "." + match[2] + "." + match[1].slice(2)) return [];
            days.push({row, key, date: key.slice(1, 11)});
        }
        const date = as_of ?? days.map(day => day.date).sort().pop();
        const matches = days.filter(day => day.date === date);
        if (matches.length !== 1) return [];
        const {row, key} = matches[0];
        function amounts(node) {
            const cells = Array.from(node.children);
            if (cells.length !== titles.length || !cells[1].matches('[data-qa="cell"]')) return null;
            const [opening, received, spent, closing] = [2, 3, 5, 7].map(i => cells[i].innerText.trim());
            return {date, opening, received, spent, closing};
        }
        // Only expand the matched day in our own tab. Never activate a
        // statement, an account row or the client-bank exchange toolbar.
        const expander = row.children[1]?.querySelector(
            '[data-qa="row-expander"].controls-TreeGrid__row-expander_collapsed');
        if (expander && visible(expander) && amounts(row)) {
            // Saby's tree control tracks the press before accepting a click.
            const rect = expander.getBoundingClientRect();
            for (const type of ["mousedown", "mouseup", "click"]) {
                if (!expander.isConnected || row.getAttribute("item-key") !== key) return [];
                expander.dispatchEvent(new MouseEvent(type, {bubbles: true, cancelable: true,
                    view: window, button: 0, clientX: rect.x + 3, clientY: rect.y + 3}));
            }
            for (let i = 0; i < 30; i++) {
                await new Promise(done => setTimeout(done, 100));
                if (location.origin + location.pathname.replace(/\/+$/, "") !== url) return [];
                if (Array.from(grid.querySelectorAll('[data-qa="row"][item-key^="' + key + '#c"]'))
                    .some(child => child.children[1] && visible(child.children[1]))) break;
            }
        }
        const parents = grid.querySelectorAll('[data-qa="row"][item-key="' + key + '"]');
        if (!grid.isConnected || parents.length !== 1 || !parents[0].querySelector(ready)) return [];
        const total = amounts(parents[0]);
        if (!total) return [];
        const result = [total];
        const seen = new Set();
        for (const child of grid.querySelectorAll('[data-qa="row"][item-key]')) {
            const id = child.getAttribute("item-key");
            if (!id.startsWith(key + "#c") || !/^#c\d+$/.test(id.slice(key.length))) continue;
            if (!child.children[1] || !visible(child.children[1])) continue;
            const detail = amounts(child);
            if (!detail || seen.has(id)) return [];
            seen.add(id);
            result.push({...detail, account: child.children[1].innerText.trim().replace(/\d{8,}/g, n => "••" + n.slice(-4))});
        }
        return result;
    }

    function rowsInView() {
        const rows = Array.from(document.querySelectorAll('[data-qa="row"]'));
        if (kind === "banks") {
            return rows.flatMap(row => {
                const name = row.querySelector('[data-qa="money-bank-purseTree-name"]');
                if (!name) return [];
                return [{
                    row_id: row.getAttribute("item-key") || name.title || name.innerText,
                    account: (name.title || name.innerText).replace(/\s+/g, " ").replace(/\d{8,}/g, n => "••" + n.slice(-4)),
                    balance: row.querySelector(".controls-DecoratorMoney")?.innerText ?? null,
                    exchange: row.querySelector('[data-qa="bank-AccountsTree-integrationCol"]')?.innerText.trim() || null
                }];
            });
        }
        const headers = new Map();
        for (const head of document.querySelectorAll(".EventsTable__GridBase__Head__Column")) {
            const key = head.closest("[column-key]")?.getAttribute("column-key");
            const name = head.querySelector(".EventsTable__GridBase__Head__TextBlock[title]")?.title;
            const due = head.querySelector(".EventsTable__GridBase__Head__ColumnBottomBlock[title]")?.title;
            if (key && name && due) headers.set(key, {title: name, due});
        }
        const result = [];
        for (const row of rows) {
            const org = row.firstElementChild?.innerText.trim();
            if (!org) continue;
            for (const cell of row.querySelectorAll("[column-key]")) {
                const header = headers.get(cell.getAttribute("column-key"));
                if (!header) continue;
                const event = cell.querySelector('[data-name="EventsTable__GridBase__EventCell"]');
                const labels = event ? Array.from(event.querySelectorAll("[title]"), el => el.title).filter(Boolean) : [];
                result.push({...header, column_id: cell.getAttribute("column-key"),
                    organization: org, status: labels.join(" / ") || null, has_event: Boolean(event)});
            }
        }
        return result;
    }

    const items = new Map();
    for (let step = 0; step < 250; step++) {
        if (location.origin + location.pathname.replace(/\/+$/, "") !== url) return [];
        const node = document.querySelector(ready);
        if (!node) return [];
        for (const row of rowsInView()) {
            const key = kind === "banks" ? row.row_id : JSON.stringify([row.organization, row.column_id]);
            items.set(key, row);
        }
        let scroll = node;
        while (scroll && (!/auto|scroll/.test(getComputedStyle(scroll).overflowY) ||
               scroll.scrollHeight <= scroll.clientHeight + 2)) scroll = scroll.parentElement;
        if (!scroll || scroll.scrollTop + scroll.clientHeight >= scroll.scrollHeight - 1) {
            return Array.from(items.values());
        }
        const before = scroll.scrollTop;
        scroll.scrollTop += Math.max(1, Math.floor(scroll.clientHeight * 0.8));
        if (before === scroll.scrollTop) return [];
        await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done())));
    }
    return [];
}
