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
        result.innerHTML = notice(res.success ? 'success' : 'danger', res.message);
    } catch (error) {
        result.innerHTML = notice('danger', error.message);
    }
};
actions['channel-type'] = toggleConfig;

document.addEventListener('DOMContentLoaded', toggleConfig);
