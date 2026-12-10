// The settings of the type chosen
function toggleConfig() {
    const type = document.getElementById('channel_type').value;
    document.querySelectorAll('[id^="config-"]').forEach(card => card.classList.toggle('hidden', card.id !== 'config-' + type));
}

// The test message of the channel being edited: its id is on the button
actions['channel-test-form'] = async (button) => {
    const result = document.getElementById('testResult');
    result.innerHTML = '<div class="spinner"></div>';
    try {
        const res = await api.post('/api/channels/' + button.dataset.channelId + '/test');
        result.innerHTML = res.success
            ? '<div class="alert alert-success"><i class="alert-icon bi bi-check-circle-fill"></i><div class="alert-content">' + escapeHtml(res.message) + '</div></div>'
            : '<div class="alert alert-danger"><i class="alert-icon bi bi-x-circle-fill"></i><div class="alert-content">' + escapeHtml(res.message) + '</div></div>';
    } catch (e) {
        result.innerHTML = '<div class="alert alert-danger"><i class="alert-icon bi bi-x-circle-fill"></i><div class="alert-content">' + escapeHtml(e.message) + '</div></div>';
    }
};
actions['channel-type'] = toggleConfig;

document.addEventListener('DOMContentLoaded', toggleConfig);
