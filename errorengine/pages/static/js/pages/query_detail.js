// The figures of the query, in its side card
(function() {
    function loadQueryStats() {
        var container = document.getElementById('queryStatsContainer');
        if (!container) return;
        var queryId = container.dataset.queryId;

        api.get('/api/stats/by-query?query_id=' + queryId + '&days=30').then(function(data) {
            var html = '';

            // Total errors (30 days)
            html += '<div class="mb-md">' +
                '<div class="text-muted mb-xs text-xs">Errors (last 30 days)</div>' +
                '<div class="flex items-center gap-sm">' +
                    '<span class="query-stat">' + data.total_errors + '</span>';
            if (data.total_errors > 0) {
                html += '<span class="badge badge-danger">total</span>';
            }
            html += '</div></div>';

            // Active errors
            html += '<div class="mb-md">' +
                '<div class="text-muted mb-xs text-xs">Active errors</div>' +
                '<div class="flex items-center gap-sm">';
            if (data.active_errors > 0) {
                html += '<span class="query-stat text-danger">' + data.active_errors + '</span>' +
                    '<span class="badge badge-danger">to resolve</span>';
            } else {
                html += '<span class="query-stat text-success">0</span>' +
                    '<span class="badge badge-success">all clear</span>';
            }
            html += '</div></div>';

            // Link to the full statistics
            html += '<a href="/stats?query_id=' + queryId + '" class="btn btn-ghost btn-sm w-full mt-md">' +
                'Full statistics <i class="bi bi-arrow-right"></i></a>';

            container.innerHTML = html;

        }).catch(function(error) {
            console.error('Error loading query stats:', error);
            container.innerHTML = '<span class="text-muted text-md">Loading failed</span>';
        });
    }

    loadQueryStats();
})();
