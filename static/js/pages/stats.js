var statsPage = {
    // The latest request of each kind: a later choice can be answered before an earlier one
    overviewRequest: 0,
    timelineRequest: 0,
    detailsRequest: 0,

    init: function() {
        this.reload();
    },

    reload: function() {
        var days = document.getElementById('periodFilter').value;
        this.loadOverview(days);
        this.loadTimeline(days);
        this.loadQueryDetails(days);
    },

    // The query the cards and the chart show, '' for all of them
    selectedQuery: function() {
        return document.getElementById('queryFilter').value;
    },

    selectQuery: function(queryId) {
        document.getElementById('queryFilter').value = queryId;
        // In the address too: a reload keeps it, and the query page links here the same way
        var url = new URL(window.location.href);
        if (queryId) {
            url.searchParams.set('query_id', queryId);
        } else {
            url.searchParams.delete('query_id');
        }
        history.replaceState(null, '', url);
        this.markSelectedRow();
        var days = document.getElementById('periodFilter').value;
        this.loadOverview(days);
        this.loadTimeline(days);
        document.getElementById('statToday').closest('.grid').scrollIntoView({block: 'nearest', behavior: 'smooth'});
    },

    markSelectedRow: function() {
        var selected = this.selectedQuery();
        document.querySelectorAll('#queryDetails tr[data-query-id]').forEach(function(row) {
            row.classList.toggle('row-selected', row.dataset.queryId === selected);
        });
    },

    loadOverview: function(days) {
        var self = this;
        var request = ++this.overviewRequest;
        var queryId = this.selectedQuery();
        api.get('/api/stats/overview?days=' + days + (queryId ? '&query_id=' + queryId : '')).then(function(data) {
            if (request !== self.overviewRequest) return;
            document.getElementById('statToday').textContent = data.errors_today;
            document.getElementById('statPeriod').textContent = data.errors_week;
            document.getElementById('statActive').textContent = data.errors_active;
            document.getElementById('statResolution').textContent =
                data.avg_resolution_hours > 0 ? data.avg_resolution_hours + 'h' : '-';

            var trendEl = document.getElementById('statTrend');
            if (data.trend_percent !== 0) {
                var icon = data.trend_direction === 'up' ? '↑' : '↓';
                var cls = data.trend_direction === 'up' ? 'negative' : 'positive';
                trendEl.innerHTML = '<span class="stat-change ' + cls + '">' + icon + ' ' + Math.abs(data.trend_percent) + '% vs previous period</span>';
            } else {
                trendEl.innerHTML = '<span class="text-muted">= unchanged</span>';
            }
        }).catch(function(error) {
            console.error('Error loading overview:', error);
        });
    },

    renderTopQueries: function(queries) {
        var container = document.getElementById('topQueries');

        if (!queries || queries.length === 0) {
            container.innerHTML = '<div class="empty-state p-lg">' +
                '<div class="empty-state-icon text-3xl"><i class="bi bi-check-circle"></i></div>' +
                '<p class="text-muted mb-0">No errors in this period</p></div>';
            return;
        }

        var maxCount = queries[0].count;
        var html = '';

        queries.forEach(function(q, i) {
            var barWidth = (q.count / maxCount) * 100;
            html += '<div class="mb-md">' +
                '<div class="flex justify-between items-center mb-xs">' +
                    '<a href="/queries/' + q.id + '" class="query-name text-md">' + escapeHtml(q.name) + '</a>' +
                    '<span class="badge badge-danger">' + q.count + '</span>' +
                '</div>' +
                '<div class="bar-track">' +
                    '<div class="bar-fill" data-width="' + barWidth + '"></div>' +
                '</div>' +
            '</div>';
        });

        container.innerHTML = html;
        this.applySizes(container);
    },

    // The sizes computed here go through element.style, which the CSP allows (it refuses style attributes):
    // data-width in %, data-height and data-bottom in px
    applySizes: function(container) {
        container.querySelectorAll('[data-width]').forEach(function(el) { el.style.width = el.dataset.width + '%'; });
        container.querySelectorAll('[data-height]').forEach(function(el) { el.style.height = el.dataset.height + 'px'; });
        container.querySelectorAll('[data-bottom]').forEach(function(el) { el.style.bottom = el.dataset.bottom + 'px'; });
    },

    loadTimeline: function(days) {
        var container = document.getElementById('timelineChart');
        if (!container) return;

        var self = this;
        var request = ++this.timelineRequest;
        var queryId = this.selectedQuery();
        api.get('/api/stats/timeline?days=' + days + (queryId ? '&query_id=' + queryId : '')).then(function(data) {
            if (request !== self.timelineRequest) return;
            if (data.length === 0 || data.every(function(d) { return d.count === 0; })) {
                container.innerHTML = '<div class="empty-state h-full flex items-center justify-center">' +
                    '<div><div class="empty-state-icon text-3xl"><i class="bi bi-bar-chart"></i></div>' +
                    '<p class="text-muted mb-0">No errors in this period</p></div></div>';
                return;
            }

            var maxCount = Math.max.apply(null, data.map(function(d) { return d.count; }));
            if (maxCount < 1) maxCount = 1;
            var chartHeight = 220;

            // A date every so many bars, as many as the width holds without overlapping (about 34 px each)
            var showEvery = Math.max(1, Math.ceil(data.length * 34 / Math.max(container.clientWidth - 28, 1)));

            var barsHtml = '';
            data.forEach(function(d, i) {
                var barHeight = Math.max(Math.round((d.count / maxCount) * chartHeight), d.count > 0 ? 4 : 0);
                var showLabel = (data.length - 1 - i) % showEvery === 0;   // today always
                var countLabel = d.count > 0
                    ? '<span class="timeline-count">' + d.count + '</span>'
                    : '';
                var dateLabel = showLabel ? d.label : '';

                barsHtml += '<div class="timeline-day">' +
                    '<div class="timeline-column">' +
                        countLabel +
                        '<div class="timeline-bar" data-height="' + barHeight + '" ' +
                             'title="' + d.label + ': ' + d.count + ' errors"></div>' +
                    '</div>' +
                    '<div class="timeline-date">' + dateLabel + '</div>' +
                '</div>';
            });

            // Grid lines - avoid duplicate values
            var gridValues = [];
            var gridHtml = '';
            [0.25, 0.5, 0.75, 1].forEach(function(ratio) {
                var val = Math.round(maxCount * ratio);
                if (val > 0 && gridValues.indexOf(val) === -1) {
                    gridValues.push(val);
                    var bottom = (val / maxCount) * chartHeight;
                    gridHtml += '<div class="timeline-grid" data-bottom="' + (bottom + 22) + '">' +
                        '<span class="timeline-grid-value">' + val + '</span>' +
                    '</div>';
                }
            });

            container.innerHTML = '<div class="timeline">' +
                gridHtml +
                '<div class="timeline-bars" data-height="' + (chartHeight + 22) + '">' +
                    barsHtml +
                '</div>' +
            '</div>';
            self.applySizes(container);

        }).catch(function(error) {
            console.error('Error loading timeline:', error);
            container.innerHTML = '<p class="text-danger text-center chart-failed">Loading failed</p>';
        });
    },

    loadQueryDetails: function(days) {
        var self = this;
        var request = ++this.detailsRequest;
        var container = document.getElementById('queryDetails');

        api.get('/api/stats/all-queries?days=' + days).then(function(data) {
            if (request !== self.detailsRequest) return;
            // Sorted by errors: its first five are the top queries, of all of them whatever is selected
            self.renderTopQueries(data.slice(0, 5).map(function(q) {
                return {id: q.id, name: q.name, count: q.error_count};
            }));
            if (data.length === 0) {
                container.innerHTML = '<div class="card-body"><div class="empty-state p-lg">' +
                    '<div class="empty-state-icon text-3xl"><i class="bi bi-inbox"></i></div>' +
                    '<p class="text-muted mb-0">No queries with errors in this period</p></div></div>';
                return;
            }

            var html = '<div class="table-container"><table class="table">' +
                '<thead><tr>' +
                    '<th>Query</th>' +
                    '<th>Tag</th>' +
                    '<th>Errors</th>' +
                    '<th>Unresolved</th>' +
                    '<th>Last error</th>' +
                '</tr></thead><tbody>';

            data.forEach(function(q) {
                var tags = q.tags
                    ? q.tags.split(',').map(function(t) {
                        return '<span class="badge badge-secondary">' + escapeHtml(t.trim()) + '</span>';
                    }).join(' ')
                    : '<span class="text-muted">—</span>';

                var activeHtml = q.active_count > 0
                    ? '<span class="text-danger font-semibold">' + q.active_count + '</span>'
                    : '<span class="text-muted">0</span>';

                html += '<tr class="row-selectable" data-query-id="' + q.id + '" title="Show in the chart">' +
                    '<td><a href="/queries/' + q.id + '" class="query-name">' + escapeHtml(q.name) + '</a></td>' +
                    '<td>' + tags + '</td>' +
                    '<td><span class="badge badge-danger">' + q.error_count + '</span></td>' +
                    '<td>' + activeHtml + '</td>' +
                    '<td><span class="text-muted text-sm">' + (q.last_error || '—') + '</span></td>' +
                '</tr>';
            });

            html += '</tbody></table></div>';
            container.innerHTML = html;
            self.markSelectedRow();

        }).catch(function(error) {
            console.error('Error loading query details:', error);
            container.innerHTML = '<div class="card-body"><p class="text-danger text-center">Loading failed</p></div>';
        });
    }
};

actions['stats-query'] = function(select) { statsPage.selectQuery(select.value); };
actions['stats-period'] = function() { statsPage.reload(); };

document.addEventListener('DOMContentLoaded', function() {
    statsPage.init();
    // A click on a row shows its query in the chart, a second one all of them again; the name opens the query
    document.getElementById('queryDetails').addEventListener('click', function(event) {
        var row = event.target.closest('tr[data-query-id]');
        if (!row || event.target.closest('a')) return;
        statsPage.selectQuery(row.dataset.queryId === statsPage.selectedQuery() ? '' : row.dataset.queryId);
    });
});
