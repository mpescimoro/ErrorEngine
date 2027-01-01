// Shows the settings of the chosen type
function toggleConfig() {
    const type = document.getElementById('channel_type').value;
    document.querySelectorAll('[id^="config-"]').forEach(
        card => card.classList.toggle('hidden', card.id !== `config-${type}`));
}

// Sends a test message through the channel being edited, whose id is on the button
actions['channel-test-form'] = async (button) => {
    const result = document.getElementById('testResult');
    result.innerHTML = '<div class="spinner"></div>';
    try {
        const sent = await api.post(`/api/channels/${button.dataset.channelId}/test`);
        result.innerHTML = notice(sent.success ? 'success' : 'danger', sent.message);
    } catch (error) {
        result.innerHTML = notice('danger', error.message);
    }
};
actions['channel-type'] = toggleConfig;

document.addEventListener('DOMContentLoaded', toggleConfig);
