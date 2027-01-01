// The figures of the query, in the card at the side
(async function() {
    const container = document.getElementById('queryStatsContainer');
    const queryId = container.dataset.queryId;
    const figure = (label, number, look, badge) => `
        <div class="mb-md">
            <div class="text-muted mb-xs text-xs">${label}</div>
            <div class="flex items-center gap-sm">
                <span class="${look}">${number}</span>
                ${badge}
            </div>
        </div>
    `;
    try {
        const data = await api.get(`/api/stats/by-query?query_id=${queryId}&days=30`);
        container.innerHTML = figure('Errors (last 30 days)', data.total_errors, 'query-stat',
                                     data.total_errors ? '<span class="badge badge-danger">total</span>' : '')
            + (data.active_errors
                ? figure('Active errors', data.active_errors, 'query-stat text-danger',
                         '<span class="badge badge-danger">to resolve</span>')
                // While its source cannot be read nobody knows: no "all clear"
                : 'failing' in container.dataset ? figure('Active errors', 0, 'query-stat', '')
                : figure('Active errors', 0, 'query-stat text-success',
                         '<span class="badge badge-success">all clear</span>'))
            + `<a href="/stats?query_id=${queryId}" class="btn btn-ghost btn-sm w-full mt-md">
                   Full statistics <i class="bi bi-arrow-right"></i></a>`;
    } catch (error) {
        console.error('Error loading query stats:', error);
        container.innerHTML = '<span class="text-muted text-md">Loading failed</span>';
    }
})();
