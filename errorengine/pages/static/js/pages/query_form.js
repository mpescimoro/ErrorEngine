// The routing rules of the query being edited. The operators of their conditions are in the JSON of the page
const editedQueryId = document.getElementById('queryForm').dataset.queryId;
if (editedQueryId) {
    routingManager.init(Number(editedQueryId), JSON.parse(document.getElementById('routingOperators').textContent));
}

/**
 * Asks for a confirmation in a modal: true when its confirm button is clicked, false when the modal is closed in any
 * other way (Cancel, X, Escape, a click outside)
 */
function askConfirmation(modalId, confirmButtonId) {
    const dialog = document.getElementById(modalId);
    dialog.returnValue = '';   // some browsers keep the answer of the last time
    document.getElementById(confirmButtonId).onclick = () => dialog.close('confirmed');
    return new Promise(resolve => {
        dialog.addEventListener('close', () => resolve(dialog.returnValue === 'confirmed'), { once: true });
        modal.open(modalId);
    });
}

// The SQL test runs the statement for real: when the server says that it can change data, the page asks first
function confirmWriting(keyword) {
    document.getElementById('sqlWarningKeyword').textContent = keyword;
    return askConfirmation('sqlWarningModal', 'sqlWarningConfirmBtn');
}

// With no day selected the query runs every day: the page says so, then saves. The validator of app.js stops the submit
// when a field is wrong: it listens first, so here the event already says whether it did
document.addEventListener('DOMContentLoaded', () => {
    const form = document.getElementById('queryForm');
    form.addEventListener('submit', async (event) => {
        if (event.defaultPrevented || form.elements.schedule_days.value) return;
        event.preventDefault();
        if (await askConfirmation('noDaysModal', 'noDaysConfirmBtn')) form.submit();
    });
});

// The interval is at most 24 hours
function limitIntervalValue() {
    const input = document.getElementById('check_interval_value');
    input.max = document.getElementById('check_interval_unit').value === 'hours' ? 24 : 1440;
    if (Number(input.value) > input.max) input.value = input.max;
}
limitIntervalValue();

actions['interval-limit'] = limitIntervalValue;
actions['sql-test'] = testSqlQuery;
actions['source-test'] = testHttpSource;
actions['sample-email'] = sendSampleEmail;
// Enter in the address field sends the sample email, instead of saving the form
document.getElementById('sampleEmailRecipients')?.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
        event.preventDefault();
        sendSampleEmail();
    }
});
