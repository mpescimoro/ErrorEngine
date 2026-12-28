// The query form: routing rules, confirmations before testing and saving, the interval

// The rules of the query being edited, with the operators of their conditions from the JSON the page carries
const editedQueryId = document.getElementById('queryForm').dataset.queryId;
if (editedQueryId) {
    routingManager.init(Number(editedQueryId), JSON.parse(document.getElementById('routingOperators').textContent));
}

// --- Confirmations before saving or testing ---

/**
 * Opens a confirmation modal. Resolves true when its confirm button is clicked,
 * false when it is closed in any other way (Cancel, X, Escape, click outside).
 */
function askConfirmation(modalId, confirmButtonId) {
    const dialog = document.getElementById(modalId);
    dialog.returnValue = '';   // some browsers keep the answer of the time before
    document.getElementById(confirmButtonId).onclick = () => dialog.close('confirmed');
    return new Promise(resolve => {
        dialog.addEventListener('close', () => resolve(dialog.returnValue === 'confirmed'), { once: true });
        modal.open(modalId);
    });
}

// The SQL test runs the statement for real: the server says when it can change data, the page asks
const sqlSafety = {
    confirm(keyword) {
        document.getElementById('sqlWarningKeyword').textContent = keyword;
        return askConfirmation('sqlWarningModal', 'sqlWarningConfirmBtn');
    }
};

// No day selected means every day: say so before saving
const scheduleCheck = {
    noDays() {
        return !document.getElementById('schedule_days').value;
    },
    confirm() {
        return askConfirmation('noDaysModal', 'noDaysConfirmBtn');
    }
};

// Before saving: the warning for no day selected, then the real submit. After the validator of app.js, which stops
// the submit when a field is wrong: its listener is added first, on the same event
document.addEventListener('DOMContentLoaded', () => {
    const form = document.getElementById('queryForm');
    form.addEventListener('submit', async (event) => {
        if (event.defaultPrevented || !scheduleCheck.noDays()) return;
        event.preventDefault();
        if (await scheduleCheck.confirm()) form.submit();
    });
});

// Limit the interval to 24 h at most
function limitIntervalValue() {
    var input = document.getElementById('check_interval_value');
    var unit = document.getElementById('check_interval_unit');
    if (unit.value === 'hours') {
        input.max = 24;
        if (parseInt(input.value) > 24) input.value = 24;
    } else {
        input.max = 1440;
        if (parseInt(input.value) > 1440) input.value = 1440;
    }
}
limitIntervalValue();

actions['interval-limit'] = limitIntervalValue;
actions['sql-test'] = () => testSqlQuery();
actions['source-test'] = () => testHttpSource();
actions['sample-email'] = () => sendSampleEmail();
// Enter in the address of the sample email sends it, instead of saving the form
document.getElementById('sampleEmailRecipients')?.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
        event.preventDefault();
        sendSampleEmail();
    }
});
