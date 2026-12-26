// The fields the selected type needs, as its driver declares them on the option
function showFieldsOfType() {
    const driver = document.getElementById('db_type').selectedOptions[0].dataset;
    document.getElementById('port').placeholder = driver.port ? `Default: ${driver.port}` : 'N/A';
    document.getElementById('networkFields').style.display = driver.network === '1' ? 'block' : 'none';
    document.getElementById('portField').style.display = driver.portField === '1' ? '' : 'none';
    document.getElementById('credentialFields').style.display = driver.credentials === '1' ? 'grid' : 'none';
    document.getElementById('databaseLabel').textContent = driver.databaseLabel;
    document.getElementById('databaseHelp').textContent = driver.databaseHelp;
}

// Connection test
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

    // Editing with the password left empty: the fields as typed, with the saved password
    const saved = button.dataset.connectionId;
    const url = saved && !data.password ? `/api/connections/${saved}/test` : '/api/connections/test';
    try {
        const result = await api.post(url, data);
        showTestResult(container, result);
    } catch (error) {
        container.innerHTML = `<div class="alert alert-danger"><i class="alert-icon bi bi-x-circle-fill"></i><div class="alert-content">${escapeHtml(error.message)}</div></div>`;
    }
};
actions['connection-type'] = showFieldsOfType;

function showTestResult(container, result) {
    if (result.status === 'ok') {
        container.innerHTML = `<div class="alert alert-success mb-md"><i class="alert-icon bi bi-check-circle-fill"></i><div class="alert-content">${escapeHtml(result.message)}</div></div>`;
    } else {
        container.innerHTML = `<div class="alert alert-danger mb-md"><i class="alert-icon bi bi-x-circle-fill"></i><div class="alert-content">${escapeHtml(result.message)}</div></div>`;
    }
}

document.addEventListener('DOMContentLoaded', showFieldsOfType);
