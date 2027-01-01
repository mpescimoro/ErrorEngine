// Shows the fields that the chosen type needs, as its driver declares them on the option
function showFieldsOfType() {
    const type = document.getElementById('db_type');
    const driver = type.selectedOptions[0].dataset;
    document.querySelectorAll('[data-needs-of]').forEach(
        needs => needs.classList.toggle('hidden', needs.dataset.needsOf !== type.value));
    document.getElementById('port').placeholder = driver.port ? `Default: ${driver.port}` : 'N/A';
    document.getElementById('networkFields').style.display = driver.network === '1' ? 'block' : 'none';
    document.getElementById('portField').style.display = driver.portField === '1' ? '' : 'none';
    document.getElementById('credentialFields').style.display = driver.credentials === '1' ? 'grid' : 'none';
    document.getElementById('databaseLabel').textContent = driver.databaseLabel;
    document.getElementById('databaseHelp').textContent = driver.databaseHelp;
}

// Tests the connection as it is in the form
actions['connection-test-form'] = async (button) => {
    const container = document.getElementById('testResult');
    container.innerHTML = '<div class="flex items-center gap-sm"><div class="spinner"></div> Testing...</div>';

    const data = {
        db_type: document.getElementById('db_type').value,
        host: document.getElementById('host').value,
        port: document.getElementById('port').value,
        database: document.getElementById('database').value,
        username: document.getElementById('username').value,
        password: document.getElementById('password').value
    };

    // For a saved connection, an empty password field means the saved password
    const saved = button.dataset.connectionId;
    const url = saved && !data.password ? `/api/connections/${saved}/test` : '/api/connections/test';
    try {
        const result = await api.post(url, data);
        container.innerHTML = notice(result.status === 'ok' ? 'success' : 'danger', result.message, '', 'mb-md');
    } catch (error) {
        container.innerHTML = notice('danger', error.message, '', 'mb-md');
    }
};
actions['connection-type'] = showFieldsOfType;

document.addEventListener('DOMContentLoaded', showFieldsOfType);
