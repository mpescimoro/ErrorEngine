// The query form: routing rules, confirmations before testing and saving, the interval
// The operators of the routing conditions, from the JSON the page carries; the id of the query being edited
const operators = JSON.parse(document.getElementById('routingOperators').textContent);
const editedQueryId = document.getElementById('queryForm').dataset.queryId;

sourceToggle.init();

if (editedQueryId) {
    routingManager.operators = operators;
    routingManager.init(Number(editedQueryId), operators);
}

// --- Confirmations before saving or testing ---

/**
 * Opens a confirmation modal. Resolves true when its confirm button is clicked,
 * false when it is closed in any other way (Cancel, X, Escape, click outside).
 */
function askConfirmation(modalId, confirmButtonId) {
    return new Promise(function(resolve) {
        var button = document.getElementById(confirmButtonId);
        var fresh = button.cloneNode(true);   // drops the listener of the previous time
        button.parentNode.replaceChild(fresh, button);

        var originalClose = modal.close.bind(modal);
        modal.close = function() {
            modal.close = originalClose;
            originalClose();
            resolve(false);
        };
        fresh.addEventListener('click', function() {
            resolve(true);   // first: closing the modal answers "cancelled" (a promise keeps the first answer)
            modal.close();
        });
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
        var input = document.getElementById('schedule_days');
        return !!input && !input.value.split(',').some(function(day) { return day.trim(); });
    },
    confirm() {
        return askConfirmation('noDaysModal', 'noDaysConfirmBtn');
    }
};

// Before saving: the warning for no day selected, then the real submit
(function() {
    var form = document.getElementById('queryForm');
    if (!form) return;

    form.addEventListener('submit', function(e) {
        // Invalid fields: the form validator shows them and stops the submit
        if (typeof validator !== 'undefined' && !validator.validateForm(form)) return;
        if (!scheduleCheck.noDays()) return;

        e.preventDefault();
        (async function() {
            if (await scheduleCheck.confirm()) form.submit();
        })();
    });
})();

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
actions['sample-email'] = () => sendSampleEmail();
// Enter in the address of the sample email sends it, instead of saving the form
document.getElementById('sampleEmailRecipients')?.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
        event.preventDefault();
        sendSampleEmail();
    }
});
