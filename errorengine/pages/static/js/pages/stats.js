// The Statistics page: the cards, the chart and the table, of every query or of the one chosen

// In pixels: the tallest bar, and the dates under the bars. .chart-box in app.css is as tall as the two together
const BARS_HEIGHT = 220;
const DATES_HEIGHT = 22;

// These sizes go through element.style, because the CSP refuses style attributes
function applySizes(box) {
    for (const [size, unit] of [['width', '%'], ['height', 'px'], ['bottom', 'px']]) {
        box.querySelectorAll(`[data-${size}]`).forEach(element => {
            element.style[size] = element.dataset[size] + unit;
        });
    }
}

function nothing(icon, text) {
    return `
        <div class="empty-state p-lg">
            <div class="empty-state-icon text-3xl"><i class="bi bi-${icon}"></i></div>
            <p class="text-muted mb-0">${text}</p>
        </div>`;
}

const statsPage = {
    // The latest request of each kind: an earlier one can be answered after it, and its answer is dropped
    latest: {},

    // The query that the cards and the chart show, '' for all of them
    get query() {
        return document.getElementById('queryFilter').value;
    },

    // Asks GET /api/stats/<kind>, and passes the answer to show, with the boxes of the page that it fills
    async load(kind, show, ...boxes) {
        const request = this.latest[kind] = {};
        const days = document.getElementById('periodFilter').value;
        const ofQuery = this.query && kind !== 'all-queries' ? `&query_id=${this.query}` : '';
        try {
            const data = await api.get(`/api/stats/${kind}?days=${days}${ofQuery}`);
            if (request === this.latest[kind]) show(data, ...boxes);
        } catch (error) {
            console.error(`Error loading ${kind}:`, error);
            boxes.forEach(box => { box.innerHTML = '<p class="text-danger text-center p-lg">Loading failed</p>'; });
        }
    },

    reload() {
        this.loadQuery();
        this.load('all-queries', (queries, top, table) => {
            this.showTop(queries, top);
            this.showTable(queries, table);
        }, document.getElementById('topQueries'), document.getElementById('queryDetails'));
    },

    loadQuery() {
        this.load('overview', this.showOverview);
        this.load('timeline', this.showTimeline, document.getElementById('timelineChart'));
    },

    select(queryId) {
        document.getElementById('queryFilter').value = queryId;
        // In the address too: a reload keeps the choice, and the page of a query links here in the same way
        history.replaceState(null, '', queryId ? `?query_id=${queryId}` : location.pathname);
        this.markSelectedRow();
        this.loadQuery();
        document.getElementById('statToday').closest('.grid').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    },

    markSelectedRow() {
        document.querySelectorAll('#queryDetails tr[data-query-id]').forEach(
            row => row.classList.toggle('row-selected', row.dataset.queryId === this.query));
    },

    showOverview(data) {
        document.getElementById('statToday').textContent = data.errors_today;
        document.getElementById('statPeriod').textContent = data.errors_week;
        document.getElementById('statActive').textContent = data.errors_active;
        document.getElementById('statResolution').textContent =
            data.avg_resolution_hours ? `${data.avg_resolution_hours}h` : '-';
        const trend = data.trend_percent;
        document.getElementById('statTrend').innerHTML = !trend ? '<span class="text-muted">= unchanged</span>'
            : `<span class="stat-change ${trend > 0 ? 'negative' : 'positive'}">${trend > 0 ? '↑' : '↓'} `
              + `${Math.abs(trend)}% vs previous period</span>`;
    },

    showTimeline(days, box) {
        const most = Math.max(...days.map(day => day.count));
        if (!most) {
            box.innerHTML = nothing('bar-chart', 'No errors in this period');
            return;
        }
        // Only some bars have a date, as many as fit in the width without overlapping (about 34 px each); today always
        // has one
        const every = Math.ceil(days.length * 34 / (box.clientWidth - 28));
        const bars = days.map((day, i) => `
            <div class="timeline-day">
                <div class="timeline-column">
                    ${day.count ? `<span class="timeline-count">${day.count}</span>` : ''}
                    <div class="timeline-bar" title="${day.label}: ${counted(day.count, 'error')}"
                         data-height="${day.count && Math.max(Math.round(day.count / most * BARS_HEIGHT), 4)}"></div>
                </div>
                <div class="timeline-date">${(days.length - 1 - i) % every ? '' : day.label}</div>
            </div>`);
        // A line at each quarter of the highest bar, and one line for each number
        const lines = [...new Set([1, 2, 3, 4].map(quarter => Math.round(most * quarter / 4)))].filter(Boolean)
            .map(number => `
            <div class="timeline-grid" data-bottom="${number / most * BARS_HEIGHT + DATES_HEIGHT}">
                <span class="timeline-grid-value">${number}</span>
            </div>`);
        box.innerHTML = `
            <div class="timeline">
                ${lines.join('')}
                <div class="timeline-bars" data-height="${BARS_HEIGHT + DATES_HEIGHT}">${bars.join('')}</div>
            </div>`;
        applySizes(box);
    },

    // The first five of all the queries, whatever is selected: they arrive sorted by number of errors
    showTop(queries, box) {
        box.innerHTML = queries.slice(0, 5).map(query => `
            <div class="mb-md">
                <div class="flex justify-between items-center mb-xs">
                    <a href="/queries/${query.id}" class="query-name wrap-any text-md">${escapeHtml(query.name)}</a>
                    <span class="badge badge-danger">${query.error_count}</span>
                </div>
                <div class="bar-track">
                    <div class="bar-fill" data-width="${query.error_count / queries[0].error_count * 100}"></div>
                </div>
            </div>`).join('') || nothing('check-circle', 'No errors in this period');
        applySizes(box);
    },

    showTable(queries, box) {
        if (!queries.length) {
            box.innerHTML = nothing('inbox', 'No queries with errors in this period');
            return;
        }
        const none = '<span class="text-muted">—</span>';
        const tags = query => query.tags.split(',').filter(tag => tag.trim())
            .map(tag => `<span class="badge badge-secondary">${escapeHtml(tag.trim())}</span>`).join(' ');
        const active = count => `<span class="${count ? 'text-danger font-semibold' : 'text-muted'}">${count}</span>`;
        box.innerHTML = `
            <div class="table-container"><table class="table table-cards">
                <thead><tr><th>Query</th><th>Tags</th><th>Errors</th><th>Unresolved</th><th>Last error</th></tr></thead>
                <tbody>${queries.map(query => `
                    <tr class="row-selectable" data-query-id="${query.id}" title="Show in the chart">
                        <td><a href="/queries/${query.id}" class="query-name">${escapeHtml(query.name)}</a></td>
                        <td data-label="Tags"${tags(query) ? '' : ' data-empty'}>${tags(query) || none}</td>
                        <td data-label="Errors"><span class="badge badge-danger">${query.error_count}</span></td>
                        <td data-label="Unresolved">${active(query.active_count)}</td>
                        <td data-label="Last error"><span class="text-muted text-sm">${query.last_error}</span></td>
                    </tr>`).join('')}
                </tbody>
            </table></div>`;
        this.markSelectedRow();
    }
};

actions['stats-query'] = select => statsPage.select(select.value);
actions['stats-period'] = () => statsPage.reload();

document.addEventListener('DOMContentLoaded', () => {
    statsPage.reload();
    // A click on a row shows its query in the chart, and a second one shows all of them again. The name opens the query
    document.getElementById('queryDetails').addEventListener('click', event => {
        const row = event.target.closest('tr[data-query-id]');
        if (!row || event.target.closest('a')) return;
        statsPage.select(row.dataset.queryId === statsPage.query ? '' : row.dataset.queryId);
    });
});
