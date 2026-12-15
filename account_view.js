// Read each rendered viewport before Saby reuses its virtual table rows.
async ({kind, url, ready}) => {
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
