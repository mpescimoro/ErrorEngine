/**
 * ErrorEngine Monitor - Main JavaScript
 * Handles UI interactions, API calls, form validation, and notifications
 */

// --- Utilities ---

/**
 * Text safe inside HTML, attribute values included: quotes too, or a value with " is cut short
 */
function escapeHtml(text) {
    if (text === null || text === undefined) return '';
    return String(text)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

/**
 * A number with its noun: 1 row, 3 rows
 */
function counted(number, one) {
    return `${number} ${one}${number === 1 ? '' : 's'}`;
}

const ICONS = {
    success: 'bi-check-circle-fill',
    warning: 'bi-exclamation-triangle-fill',
    danger: 'bi-x-circle-fill',
    info: 'bi-info-circle-fill'
};

/**
 * The HTML of a notice inside a page, its title and its text escaped
 */
function notice(type, text, title = '', classes = '') {
    return `
        <div class="alert alert-${type} ${classes}" role="alert">
            <i class="alert-icon bi ${ICONS[type]}"></i>
            <div class="alert-content">
                ${title ? `<div class="alert-title">${escapeHtml(title)}</div>` : ''}
                ${escapeHtml(text)}
            </div>
        </div>
    `;
}

/**
 * Asks for confirmation before submitting forms with data-confirm (e.g. deletions).
 * The text lives in an attribute, not in inline JavaScript: a name with apostrophes
 * or with code in it stays text, and the confirmation always appears.
 */
document.addEventListener('submit', (event) => {
    const message = event.target.dataset ? event.target.dataset.confirm : null;
    if (message && !window.confirm(message)) {
        event.preventDefault();
    }
});

/**
 * Debounce function
 */
function debounce(func, wait) {
    let timeout;
    return function executedFunction(...args) {
        const later = () => {
            clearTimeout(timeout);
            func(...args);
        };
        clearTimeout(timeout);
        timeout = setTimeout(later, wait);
    };
}

// --- API client ---

const api = {
    /**
     * Make API request
     */
    async request(url, method = 'GET', data = null) {
        const options = {
            method,
            headers: {
                'Content-Type': 'application/json',
                'Accept': 'application/json',
                // Without it, the server refuses the requests that change something (CSRF)
                'X-CSRF-Token': document.querySelector('meta[name="csrf-token"]')?.content || ''
            }
        };

        if (data && method !== 'GET') {
            options.body = JSON.stringify(data);
        }

        try {
            const response = await fetch(url, options);
            const result = await response.json();

            if (!response.ok) {
                throw new Error(result.message || `HTTP ${response.status}`);
            }

            return result;
        } catch (error) {
            if (error.name === 'TypeError' && error.message.includes('fetch')) {
                throw new Error('Connection error. Check your network.');
            }
            throw error;
        }
    },

    get(url) { return this.request(url, 'GET'); },
    post(url, data) { return this.request(url, 'POST', data); },

    // Run now and Test answer with a job: its result is asked for until it is there
    async job(url, data) {
        const started = await this.post(url, data);
        if (!started.job) return started;   // refused, or a confirmation to ask for, before starting
        for (let wait = 400; ; wait = Math.min(wait * 2, 3000)) {
            await new Promise(resolve => setTimeout(resolve, wait));
            const job = await this.get(`/api/jobs/${started.job}`);
            if (job.status === 'done') return job.result;
            if (job.status === 'failed') throw new Error(job.message);
        }
    },
    put(url, data) { return this.request(url, 'PUT', data); },
    delete(url) { return this.request(url, 'DELETE'); }
};

// --- Toasts ---

const toast = {
    show(message, type) {
        const toastEl = document.createElement('div');
        toastEl.className = `toast toast-${type}`;
        toastEl.innerHTML = `
            <i class="toast-icon bi ${ICONS[type]}"></i>
            <div class="toast-content">${escapeHtml(message)}</div>
            <button class="toast-close" aria-label="Close notification">&times;</button>
        `;
        document.querySelector('.toast-container').appendChild(toastEl);

        const hide = () => {
            toastEl.classList.add('hiding');
            setTimeout(() => toastEl.remove(), 300);
        };
        toastEl.querySelector('.toast-close').addEventListener('click', hide);
        setTimeout(hide, 4000);
    },

    success(message) { this.show(message, 'success'); },
    warning(message) { this.show(message, 'warning'); },
    error(message) { this.show(message, 'danger'); },
    info(message) { this.show(message, 'info'); }
};

// --- Form validation ---

// ASCII without spaces, as on the server (validators.py): smtplib cannot send to other letters
const EMAIL_PATTERN = /^[\x21-\x3f\x41-\x7e]+@[\x21-\x3f\x41-\x7e]+\.[\x21-\x3f\x41-\x7e]+$/;

const validator = {
    /**
     * What is wrong with a field; empty when nothing is
     */
    problemOf(input) {
        const value = input.value.trim();
        const rules = input.dataset;

        if (rules.required !== undefined && !value) return 'Required field';
        if (rules.minLength && value.length < parseInt(rules.minLength)) return `Minimum ${rules.minLength} characters`;
        if (rules.maxLength && value.length > parseInt(rules.maxLength)) return `Maximum ${rules.maxLength} characters`;

        // data-email-list has no value: its dataset entry is '', so present, not true
        if (rules.emailList !== undefined) {
            const wrong = value.split(',').map(e => e.trim()).find(e => e && !EMAIL_PATTERN.test(e));
            if (wrong) return `Invalid email: ${wrong}`;
        }
        if (input.type === 'number' && value) {
            const num = parseFloat(value);
            if (input.min && num < parseFloat(input.min)) return `Minimum value: ${input.min}`;
            if (input.max && num > parseFloat(input.max)) return `Maximum value: ${input.max}`;
        }
        return '';
    },

    /**
     * Checks a field, and shows what is wrong with it below: true when nothing is
     */
    validateField(input) {
        const problem = this.problemOf(input);
        input.classList.toggle('is-invalid', problem !== '');
        input.setAttribute('aria-invalid', problem !== '');

        const formGroup = input.closest('.form-group');
        if (formGroup) {
            // Its own for each field, as a group can hold two; read by screen readers after the help of the field
            const id = `${input.id || input.name}-error`;
            const described = (input.getAttribute('aria-describedby') || '').split(' ').filter(part => part && part !== id);
            document.getElementById(id)?.remove();
            if (problem) {
                const errorEl = document.createElement('div');
                errorEl.id = id;
                errorEl.className = 'form-error';
                errorEl.setAttribute('role', 'alert');
                errorEl.textContent = problem;
                formGroup.appendChild(errorEl);
                described.push(id);
            }
            if (described.length) {
                input.setAttribute('aria-describedby', described.join(' '));
            } else {
                input.removeAttribute('aria-describedby');
            }
        }
        return problem === '';
    },

    /**
     * Validate entire form
     */
    validateForm(form) {
        const inputs = form.querySelectorAll('input, textarea, select');
        let isValid = true;
        let firstInvalid = null;

        inputs.forEach(input => {
            if (!this.validateField(input)) {
                isValid = false;
                if (!firstInvalid) firstInvalid = input;
            }
        });

        if (firstInvalid) {
            firstInvalid.focus();
        }

        return isValid;
    },

    /**
     * Setup real-time validation on form
     */
    setupForm(form) {
        const inputs = form.querySelectorAll('input, textarea, select');

        inputs.forEach(input => {
            input.addEventListener('blur', () => this.validateField(input));

            input.addEventListener('input', debounce(() => {
                if (input.classList.contains('is-invalid')) {
                    this.validateField(input);
                }
            }, 300));
        });

        form.addEventListener('submit', (e) => {
            if (!this.validateForm(form)) {
                e.preventDefault();
                toast.warning('Please fix the errors in the form');
            }
        });
    }
};

// --- Modals ---

const modal = {
    current: null,

    open(modalId) {
        const modalEl = document.getElementById(modalId);
        if (!modalEl) return;

        let backdrop = document.querySelector('.modal-backdrop');
        if (!backdrop) {
            backdrop = document.createElement('div');
            backdrop.className = 'modal-backdrop';
            document.body.appendChild(backdrop);
        }

        modalEl.classList.add('show');
        backdrop.classList.add('show');
        document.body.style.overflow = 'hidden';

        setTimeout(() => {
            const firstInput = modalEl.querySelector('input, textarea, select');
            if (firstInput) firstInput.focus();
        }, 100);

        this.current = modalEl;

        backdrop.onclick = () => this.close();

        document.addEventListener('keydown', this.handleEscape);
    },

    close() {
        if (!this.current) return;

        const backdrop = document.querySelector('.modal-backdrop');

        this.current.classList.remove('show');
        if (backdrop) backdrop.classList.remove('show');
        document.body.style.overflow = '';

        this.current = null;
        document.removeEventListener('keydown', this.handleEscape);
    },

    handleEscape(e) {
        if (e.key === 'Escape') {
            modal.close();
        }
    }
};

// --- Sidebar ---

const sidebar = {
    init() {
        const toggle = document.querySelector('.sidebar-toggle');
        const menu = document.querySelector('.sidebar');
        const backdrop = document.querySelector('.sidebar-backdrop');

        const show = (open) => {
            menu.classList.toggle('open', open);
            backdrop.classList.toggle('show', open);
            toggle.setAttribute('aria-expanded', open);
        };
        toggle.addEventListener('click', () => show(!menu.classList.contains('open')));
        backdrop.addEventListener('click', () => show(false));
    }
};

// --- Clock ---

const clock = {
    element: null,

    init() {
        this.element = document.getElementById('currentTime');
        if (this.element) {
            this.update();
            setInterval(() => this.update(), 1000);
        }
    },

    update() {
        if (this.element) {
            this.element.textContent = new Date().toLocaleString('en-GB', {
                weekday: 'short',
                day: '2-digit',
                month: '2-digit',
                year: '2-digit',
                hour: '2-digit',
                minute: '2-digit'
            });
        }
    }
};

// --- Queries ---

const queryManager = {
    /**
     * Run a query immediately
     */
    async run(queryId) {
        toast.info('Running...');

        try {
            const result = await api.job(`/api/queries/${queryId}/run`);

            if (result.status === 'success') {
                toast.success(`Done: ${counted(result.rows_returned, 'row')}, ${counted(result.new_errors, 'new error')}`);
                // The source was read, but the notifications did not all go out
                if (result.error_message) toast.warning(result.error_message);
            } else if (result.status === 'skipped') {
                toast.warning(result.error_message || 'Skipped: outside schedule');
            } else {
                toast.error(result.error_message || 'Unknown error');
            }

            setTimeout(() => location.reload(), 1500);

        } catch (error) {
            toast.error(`Error: ${error.message}`);
        }
    },

    /**
     * Toggle query active state
     */
    async toggle(queryId) {
        try {
            const result = await api.post(`/api/queries/${queryId}/toggle`);
            toast.success(result.is_active ? 'Query activated' : 'Query deactivated');
            setTimeout(() => location.reload(), 500);
        } catch (error) {
            toast.error(`Error: ${error.message}`);
        }
    }
};

// --- Errors ---

const errorManager = {
    /**
     * Resolve an error manually
     */
    async resolve(errorId) {
        if (!confirm('Mark this error as resolved?\n\nIf the query still returns it, it comes back '
                     + 'as a new error at the next check and is notified again.')) return;

        try {
            await api.post(`/api/errors/${errorId}/resolve`);
            toast.success('Error marked as resolved');
            setTimeout(() => location.reload(), 500);
        } catch (error) {
            toast.error(`Error: ${error.message}`);
        }
    },

    // Who is on it: the name typed, shown in the lists; no more reminders for the error
    async assign(errorId, current = '') {
        const name = prompt('Who is on it?', current);
        if (name === null) return;
        if (!name.trim()) {
            toast.error('Type the name of who is on it');
            return;
        }
        await this.setState(errorId, 'assigned', name.trim());
    },

    async ignore(errorId) {
        if (!confirm('Ignore this error?\n\nIt leaves the list and gets no notifications or reminders. If it '
                     + 'resolves and comes back, it is a new error and is notified.')) return;
        await this.setState(errorId, 'ignored');
    },

    // state null: back to an open error
    async setState(errorId, state, assignedTo = null) {
        try {
            await api.post(`/api/errors/${errorId}/state`, {state, assigned_to: assignedTo});
            toast.success(state === 'ignored' ? 'Error ignored' : state === 'assigned' ? `Assigned to ${assignedTo}`
                          : 'Error open again');
            setTimeout(() => location.reload(), 500);
        } catch (error) {
            toast.error(`Error: ${error.message}`);
        }
    }
};

// --- Pause of the notifications ---

const notificationPause = {
    async start(minutes) {
        try {
            await api.post('/api/notifications/pause', {minutes});
            modal.close();
            toast.success('Notifications paused');
            setTimeout(() => location.reload(), 500);
        } catch (error) {
            toast.error(`Error: ${error.message}`);
        }
    },

    async resume() {
        try {
            await api.delete('/api/notifications/pause');
            toast.success('Notifications resumed: what the pause held goes out within a minute');
            setTimeout(() => location.reload(), 800);
        } catch (error) {
            toast.error(`Error: ${error.message}`);
        }
    }
};

// --- Routing rules ---

const routingManager = {
    rules: [],
    channels: [],
    operators: [],
    queryId: null,

    init(queryId, operators) {
        this.queryId = queryId;
        this.operators = operators;
        // What makes a channel idle can change in the form too, before it is saved
        document.querySelectorAll('#routing_enabled, #routing_no_match_action, input[name="routing_default_channels"]')
            .forEach(input => input.addEventListener('change', () => this.checkChannels()));
        this.loadRules();
    },

    async loadRules() {
        try {
            const data = await api.get(`/api/queries/${this.queryId}/routing/rules`);
            this.rules = data.rules;
            this.channels = data.channels;
            this.render();
            this.renderTester();

            const fieldsData = await api.get(`/api/queries/${this.queryId}/fields`);
            window.availableFields = fieldsData.fields.map(f => f.name);
        } catch (error) {
            console.error('Error loading routing rules:', error);
        }
    },

    render() {
        this.checkChannels();
        document.getElementById('noRulesMessage').classList.toggle('hidden', this.rules.length > 0);
        document.getElementById('routingRulesContainer').innerHTML = this.rules.map((rule, idx) => `
            <div class="routing-rule">
                <div class="routing-rule-info">
                    <div class="routing-rule-name">
                        ${escapeHtml(rule.name) || `Rule ${idx + 1}`}
                        <span class="badge badge-secondary">${counted(rule.conditions.length, 'condition')}</span>
                        ${rule.stop_on_match ? '<span class="badge badge-warning">STOP</span>' : ''}
                        ${!rule.is_active ? '<span class="badge badge-secondary">Paused</span>' : ''}
                    </div>
                    <div class="routing-rule-recipients">→ ${escapeHtml(this.destinations(rule))}</div>
                </div>
                <div class="actions">
                    <button type="button" class="btn btn-ghost btn-sm btn-icon"
                            data-action="rule-edit" data-rule-id="${rule.id}"
                            aria-label="Edit rule">
                        <i class="bi bi-pencil"></i>
                    </button>
                    <button type="button" class="btn btn-ghost btn-sm btn-icon text-danger"
                            data-action="rule-delete" data-rule-id="${rule.id}"
                            aria-label="Delete rule">
                        <i class="bi bi-trash"></i>
                    </button>
                </div>
            </div>
        `).join('');
    },

    // An active channel of the query in no active rule and not a default one gets no errors, only the alerts of
    // a query that cannot read its source: it looks as if it worked
    checkChannels() {
        const defaults = document.getElementById('routing_no_match_action').value === 'send_default'
            ? [...document.querySelectorAll('input[name="routing_default_channels"]:checked')].map(b => Number(b.value))
            : [];
        const named = new Set([...this.rules.filter(r => r.is_active).flatMap(r => r.channel_ids), ...defaults]);
        const idle = this.channels.filter(c => c.is_active && !named.has(c.id)).map(c => c.name);
        document.getElementById('routingIdleChannels').innerHTML =
            document.getElementById('routing_enabled').checked && idle.length
                ? notice('warning', `No errors reach ${idle.join(', ')}, only the alerts of a query that cannot read its `
                         + `source: name ${idle.length > 1 ? 'them' : 'it'} in a rule or among the default channels.`,
                         '', 'mt-md')
                : '';
    },

    // Recipients and the names of the channels of the query the rule names
    destinations(rule) {
        const names = this.channels.filter(c => rule.channel_ids.includes(c.id)).map(c => c.name);
        return [rule.recipients, ...names].filter(Boolean).join(', ');
    },

    openModal(rule = null) {
        const isEdit = !!rule;

        document.getElementById('ruleModalTitle').textContent = isEdit ? 'Edit rule' : 'New rule';
        document.getElementById('ruleId').value = rule?.id || '';
        document.getElementById('ruleName').value = rule?.name || '';
        document.getElementById('ruleRecipients').value = rule?.recipients || '';
        const named = rule?.channel_ids || [];
        document.getElementById('ruleChannels').innerHTML = this.channels.length ? this.channels.map(c => `
            <label class="form-check">
                <input type="checkbox" class="form-check-input rule-channel" value="${c.id}"
                       ${named.includes(c.id) ? 'checked' : ''}>
                <span class="form-check-label">${escapeHtml(c.name)}${c.is_active ? '' : ' (inactive)'}</span>
            </label>
        `).join('') : '<span class="text-muted">The query has no channels</span>';
        document.getElementById('ruleConditionLogic').value = rule?.condition_logic || 'AND';
        document.getElementById('rulePriority').value = rule?.priority || 0;
        document.getElementById('ruleStopOnMatch').checked = rule?.stop_on_match || false;
        // A new rule starts active; an existing one keeps its state
        document.getElementById('ruleIsActive').checked = rule ? rule.is_active !== false : true;

        document.getElementById('fieldsList').innerHTML = (window.availableFields || [])
            .map(field => `<option value="${escapeHtml(field)}">`).join('');
        document.getElementById('conditionsContainer').innerHTML = '';
        (rule?.conditions || []).forEach(condition => this.addConditionRow(condition));
        this.updateConditionsHint();
        modal.open('ruleModal');
    },

    addConditionRow(condition = null) {
        const row = document.createElement('div');
        row.className = 'condition-row';
        row.innerHTML = `
            <div>
                <input type="text" class="form-control cond-field"
                       placeholder="Field" list="fieldsList"
                       value="${escapeHtml(condition?.field_name || '')}"
                       aria-label="Field name">
            </div>
            <div>
                <select class="form-control form-select cond-operator" aria-label="Operator">
                    ${this.operators.map(op => `
                        <option value="${op.value}" ${condition?.operator === op.value ? 'selected' : ''}>
                            ${escapeHtml(op.label)}
                        </option>
                    `).join('')}
                </select>
            </div>
            <div>
                <input type="text" class="form-control cond-value"
                       placeholder="Value"
                       value="${escapeHtml(condition?.value || '')}"
                       aria-label="Value">
            </div>
            <div class="flex items-center gap-sm">
                <label class="form-check" title="Case sensitive">
                    <input type="checkbox" class="form-check-input cond-case"
                           ${condition?.case_sensitive ? 'checked' : ''}>
                    <span class="form-check-label">Aa</span>
                </label>
                <button type="button" class="btn btn-ghost btn-sm btn-icon text-danger"
                        data-action="condition-remove" aria-label="Remove condition">
                    <i class="bi bi-x-lg"></i>
                </button>
            </div>
        `;

        document.getElementById('conditionsContainer').appendChild(row);
        this.updateConditionsHint();
    },

    updateConditionsHint() {
        const conditions = document.getElementById('conditionsContainer').children.length;
        document.getElementById('noConditionsHint').classList.toggle('hidden', conditions > 0);
    },

    async save() {
        const ruleId = document.getElementById('ruleId').value;
        const recipients = document.getElementById('ruleRecipients').value.trim();
        const channelIds = [...document.querySelectorAll('.rule-channel:checked')].map(box => Number(box.value));

        if (!recipients && !channelIds.length) {
            toast.warning('Enter at least one recipient, or choose a channel');
            document.getElementById('ruleRecipients').focus();
            return;
        }

        const conditions = [];
        document.querySelectorAll('.condition-row').forEach(row => {
            const field = row.querySelector('.cond-field').value.trim();
            if (field) {
                conditions.push({
                    field_name: field,
                    operator: row.querySelector('.cond-operator').value,
                    value: row.querySelector('.cond-value').value,
                    case_sensitive: row.querySelector('.cond-case').checked
                });
            }
        });

        const ruleData = {
            name: document.getElementById('ruleName').value.trim(),
            recipients,
            channel_ids: channelIds,
            condition_logic: document.getElementById('ruleConditionLogic').value,
            priority: parseInt(document.getElementById('rulePriority').value) || 0,
            stop_on_match: document.getElementById('ruleStopOnMatch').checked,
            is_active: document.getElementById('ruleIsActive').checked,
            conditions
        };

        const url = `/api/queries/${this.queryId}/routing/rules`;
        try {
            await (ruleId ? api.put(`${url}/${ruleId}`, ruleData) : api.post(url, ruleData));
            modal.close();
            toast.success('Rule saved');
            this.loadRules();
        } catch (error) {
            toast.error(`Error: ${error.message}`);
        }
    },

    // A value to type for each field of the conditions
    renderTester() {
        const fields = [...new Set(this.rules.flatMap(r => r.conditions.map(c => c.field_name)))];
        document.getElementById('routingTestFields').innerHTML = fields.map(field => `
            <div class="form-group mb-0">
                <label class="form-label font-mono">${escapeHtml(field)}</label>
                <input type="text" class="form-control routing-test-value" data-field="${escapeHtml(field)}">
            </div>
        `).join('');
        document.getElementById('routingTestTyped').classList.toggle('hidden', fields.length === 0);
    },

    testTyped() {
        const error = {};
        document.querySelectorAll('.routing-test-value').forEach(input => { error[input.dataset.field] = input.value; });
        this.test({ errors: [error] });
    },

    // Without a body, the active errors of the query
    async test(body) {
        const box = document.getElementById('routingTestResults');
        box.innerHTML = '<div class="spinner"></div>';
        try {
            const result = await api.post(`/api/queries/${this.queryId}/routing/test`, body);
            if (!result.errors.length) {
                box.innerHTML = `<p class="text-muted mb-0">${escapeHtml(result.message)}</p>`;
                return;
            }
            const list = items => items.length ? escapeHtml(items.join(', ')) : '<span class="text-muted">none</span>';
            box.innerHTML = `
                <div class="table-container"><table class="table">
                    <thead><tr><th>Error</th><th>Rules</th><th>Recipients</th><th>Channels</th></tr></thead>
                    <tbody>${result.errors.map(route => `
                        <tr>
                            <td class="font-mono">${escapeHtml(Object.entries(route.error).slice(0, 3)
                                .map(([field, value]) => `${field}: ${value}`).join(' | '))}</td>
                            <td>${list(route.rules)}</td>
                            <td>${list(route.recipients)}</td>
                            <td>${list(route.channels)}</td>
                        </tr>`).join('')}
                    </tbody>
                </table></div>`;
        } catch (error) {
            box.innerHTML = '';
            toast.error(`Error: ${error.message}`);
        }
    },

    edit(ruleId) {
        const rule = this.rules.find(r => r.id === ruleId);
        if (rule) {
            this.openModal(rule);
        }
    },

    async delete(ruleId) {
        if (!confirm('Delete this rule?')) return;

        try {
            await api.delete(`/api/queries/${this.queryId}/routing/rules/${ruleId}`);
            toast.success('Rule deleted');
            this.loadRules();
        } catch (error) {
            toast.error(`Error: ${error.message}`);
        }
    }
};

// --- Day picker ---

const dayPicker = {
    init() {
        const input = document.getElementById('schedule_days');
        if (!input) return;

        const buttons = [...document.querySelectorAll('.day-picker-btn')];
        buttons.forEach(btn => btn.addEventListener('click', () => {
            btn.setAttribute('aria-pressed', btn.classList.toggle('active'));
            input.value = buttons.filter(b => b.classList.contains('active')).map(b => b.dataset.day).join(',');
        }));
    }
};

// --- Source type ---

const sourceToggle = {
    init() {
        const select = document.getElementById('source_type');
        if (!select) return;

        select.addEventListener('change', () => this.update(select.value));
        this.update(select.value);
    },

    update(type) {
        document.getElementById('dbConnectionGroup').classList.toggle('hidden', type === 'http');
        document.getElementById('source-database').classList.toggle('hidden', type === 'http');
        document.getElementById('source-http').classList.toggle('hidden', type !== 'http');
    }
};

// --- Test query and sample email of the query form ---

async function testSqlQuery() {
    const connId = document.getElementById('db_connection_id').value;
    const sql = document.getElementById('sql_query').value;
    const container = document.getElementById('testResults');

    if (!connId) {
        toast.warning('Select a database connection');
        return;
    }
    if (!sql.trim()) {
        toast.warning('Enter a SQL query');
        return;
    }

    container.classList.remove('hidden');
    container.innerHTML = '<div class="flex items-center justify-center p-lg"><div class="spinner"></div></div>';

    try {
        const url = `/api/connections/${connId}/test-query`;
        const keyFields = document.getElementById('key_fields').value;
        const asked = { sql, key_fields: keyFields };
        let result = await api.job(url, asked);
        // The test runs the statement for real: one that can change data, the server asks to confirm first
        if (result.confirm) {
            container.classList.add('hidden');
            if (!(await sqlSafety.confirm(result.confirm))) return;
            container.classList.remove('hidden');
            result = await api.job(url, { ...asked, confirm_write: true });
        }

        if (result.valid) {
            let html = notice('success', `${counted(result.row_count, 'row')} returned`, 'Valid query');

            // The routing conditions suggest these columns; the key fields must be among them
            const columns = result.columns;
            window.availableFields = columns;
            window.lastTestResult = { columns, rows: result.sample_rows };  // for the sample email
            const known = columns.map(c => String(c).toUpperCase());
            const missing = keyFields.split(',').map(f => f.trim()).filter(f => f && !known.includes(f.toUpperCase()));
            if (columns.length && missing.length) {
                html += notice('warning', `Key fields not among the columns: ${missing.join(', ')}. The checks fail until `
                               + 'they match.', '', 'mt-md');
            } else if (result.errors !== null && result.errors < result.row_count) {
                html += notice('warning', `${result.row_count} rows are ${counted(result.errors, 'error')}: those with `
                               + `the same ${keyFields} count as one.`, '', 'mt-md');
            }

            if (result.sample_rows.length > 0) {
                html += '<div class="table-container mt-md"><table class="table"><thead><tr>';
                columns.forEach(col => {
                    html += `<th>${escapeHtml(col)}</th>`;
                });
                html += '</tr></thead><tbody>';

                result.sample_rows.forEach(row => {
                    html += '<tr>';
                    columns.forEach(col => {
                        const val = row[col];
                        html += `<td>${val !== null ? escapeHtml(String(val)) : '<span class="text-muted">NULL</span>'}</td>`;
                    });
                    html += '</tr>';
                });
                html += '</tbody></table></div>';
            }

            container.innerHTML = html;
        } else {
            container.innerHTML = notice('danger', result.error, 'Error');
        }
    } catch (error) {
        container.innerHTML = notice('danger', error.message);
    }
}

async function sendSampleEmail() {
    const input = document.getElementById('sampleEmailRecipients');
    const box = document.getElementById('sampleEmailResult');
    const btn = document.getElementById('sampleEmailBtn');
    if (!input.value.trim()) {
        toast.warning('Enter an email address');
        return;
    }
    const form = document.getElementById('queryForm');
    const field = name => (form.elements[name] ? form.elements[name].value : '');
    const tested = window.lastTestResult || {};

    btn.disabled = true;
    let result;
    try {
        // The values in the form, saved or not
        result = await api.post('/api/test/sample-email', {
            recipients: input.value,
            query_id: form.dataset.queryId || null,
            name: field('name'),
            description: field('description'),
            key_fields: field('key_fields'),
            email_subject: field('email_subject'),
            email_template: field('email_template'),
            columns: tested.columns || null,
            rows: tested.rows || null
        });
    } catch (error) {
        result = { success: false, message: error.message };
    }
    btn.disabled = false;

    box.innerHTML = notice(result.success ? 'success' : 'danger', result.message, '', 'mt-sm mb-0')
        + (result.warning ? notice('warning', result.warning, '', 'mt-sm mb-0') : '');
    box.classList.remove('hidden');
}

// --- Test email of the Settings page ---

async function sendTestEmail() {
    const recipient = document.getElementById('testEmailRecipient').value;
    if (!recipient) {
        toast.warning('Enter an email address');
        return;
    }

    const btn = document.getElementById('testEmailBtn');
    btn.disabled = true;
    try {
        const result = await api.post('/api/test/email', { recipient });
        if (result.success) {
            toast.success('Test email sent!');
        } else {
            toast.error(result.message);
        }
    } catch (error) {
        toast.error(`Error: ${error.message}`);
    }
    btn.disabled = false;
}

// --- Countdown to the next check ---

const nextCheckTimer = {
    element: null,
    queryNameElement: null,
    secondsRemaining: 0,

    init() {
        this.element = document.getElementById('nextCheckTime');
        this.queryNameElement = document.getElementById('nextCheckQuery');
        if (this.element) {
            this.update();
            setInterval(() => this.update(), 30000);
            setInterval(() => this.tick(), 1000);
        }
    },

    async update() {
        try {
            const data = await api.get('/api/scheduler/next');

            if (data.has_scheduled) {
                this.secondsRemaining = data.seconds_remaining;
                this.element.textContent = this.formatTime(this.secondsRemaining);
                this.queryNameElement.textContent = data.query_name;
            } else {
                this.secondsRemaining = -1;
                this.element.textContent = '—';
                this.queryNameElement.textContent = data.message;
            }
        } catch (error) {
            console.error('Error fetching next check:', error);
            this.element.textContent = '—';
        }
    },

    tick() {
        if (this.secondsRemaining < 0) return;

        this.secondsRemaining--;

        if (this.secondsRemaining <= 0) {
            this.element.textContent = 'Running...';
            // The check starts now: ask again once it had time to run
            setTimeout(() => this.update(), 3000);
        } else {
            this.element.textContent = this.formatTime(this.secondsRemaining);
        }
    },

    formatTime(totalSeconds) {
        if (totalSeconds <= 0) return 'Now';

        const minutes = Math.floor(totalSeconds / 60);
        const seconds = totalSeconds % 60;

        if (minutes >= 60) {
            const hours = Math.floor(minutes / 60);
            const mins = minutes % 60;
            return `${hours}h ${mins}m`;
        }

        if (minutes > 0) {
            return `${minutes}m ${seconds.toString().padStart(2, '0')}s`;
        }

        return `${seconds}s`;
    }
};

// --- Expandable error details ---

const errorExpander = {
    toggle(button, errorId) {
        const content = document.getElementById(`error-details-${errorId}`);
        if (!content) return;

        const isExpanded = content.classList.contains('show');

        content.classList.toggle('show');

        button.classList.toggle('expanded');

        button.setAttribute('aria-expanded', !isExpanded);
    }
};

// --- Settings page ---

const settingsPage = {
    init() {
        this.loadCleanupStats();
        this.loadConnectionsStatus();
    },

    async loadCleanupStats() {
        const container = document.getElementById('cleanupStats');
        if (!container) return;

        container.innerHTML = '<div class="flex items-center justify-center p-md"><div class="spinner"></div></div>';

        try {
            const stats = await api.get('/api/cleanup/stats');

            container.innerHTML = `
                <div class="grid grid-cols-2 gap-md">
                    <div>
                        <div class="text-muted mb-xs">Run logs</div>
                        <div class="stat-value text-2xl">${stats.counts.query_logs}</div>
                        <div class="text-muted text-xs">
                            Retention: ${stats.retention_config.log_retention_days} days
                        </div>
                    </div>
                    <div>
                        <div class="text-muted mb-xs">Email log</div>
                        <div class="stat-value text-2xl">${stats.counts.email_logs}</div>
                        <div class="text-muted text-xs">
                            Retention: ${stats.retention_config.email_log_retention_days} days
                        </div>
                    </div>
                    <div>
                        <div class="text-muted mb-xs">Active errors</div>
                        <div class="stat-value text-2xl">${stats.counts.active_errors}</div>
                    </div>
                    <div>
                        <div class="text-muted mb-xs">Resolved errors</div>
                        <div class="stat-value text-2xl">${stats.counts.resolved_errors}</div>
                        <div class="text-muted text-xs">
                            Retention: ${stats.retention_config.resolved_errors_retention_days} days
                        </div>
                    </div>
                </div>
            `;
        } catch (error) {
            container.innerHTML = notice('danger', `Error: ${error.message}`);
        }
    },

    async loadConnectionsStatus() {
        const container = document.getElementById('connectionsStatus');
        if (!container) return;

        try {
            const connections = await api.get('/api/connections');

            if (connections.length === 0) {
                container.innerHTML = notice('warning', 'No connections configured');
                return;
            }

            let html = '<div class="table-container"><table class="table"><tbody>';
            connections.forEach(conn => {
                html += `
                    <tr>
                        <td><strong>${escapeHtml(conn.name)}</strong></td>
                        <td><span class="badge badge-primary">${escapeHtml(conn.db_label || conn.db_type)}</span></td>
                        <td class="text-muted">${escapeHtml(conn.db_type === 'sqlite' ? (conn.database || '') : (conn.host || ''))}</td>
                    </tr>
                `;
            });
            html += '</tbody></table></div>';
            html += `<p class="text-muted mt-sm">${counted(connections.length, 'active connection')}</p>`;

            container.innerHTML = html;
        } catch (error) {
            container.innerHTML = notice('danger', `Loading failed: ${error.message}`);
        }
    },

    async runCleanup() {
        if (!confirm('Run a full manual cleanup?\n\nThis deletes:\n• All run logs\n• All email logs\n• All resolved errors\n\nActive errors are NOT touched.\n\nContinue?')) return;

        try {
            const deleted = (await api.post('/api/cleanup/run')).result;
            toast.success(`Cleanup done: ${counted(deleted.query_logs_deleted, 'run log')}, `
                          + `${counted(deleted.email_logs_deleted, 'email log')} and `
                          + `${counted(deleted.resolved_errors_deleted, 'resolved error')} deleted`);
            this.loadCleanupStats();
        } catch (error) {
            toast.error(`Error: ${error.message}`);
        }
    }
};

// --- Live updates ---
// Every 30 s: update the error counter in the menu and reload the pages with
// data-live-reload (Errors, Dashboard), or show a notice if the user is working there

const liveUpdates = {
    intervalMs: 30000,
    signature: null,
    pending: false,

    init() {
        const signature = document.body.dataset.errorsSignature;
        if (!signature) return;
        this.signature = signature;
        setInterval(() => this.check(), this.intervalMs);
        document.addEventListener('visibilitychange', () => {
            if (!document.hidden && this.pending) this.reload();
        });
    },

    async check() {
        let data;
        try {
            const response = await fetch('/api/errors/summary', {
                headers: { 'Accept': 'application/json' },
                cache: 'no-store'
            });
            if (response.status === 401) {
                // Session expired: reloading goes back to the sign-in page
                location.reload();
                return;
            }
            if (!response.ok) return;
            data = await response.json();
        } catch (error) {
            return;  // Server temporarily unreachable: try again at the next round
        }

        this.updateBadge(data.active);

        if (data.signature !== this.signature) {
            this.signature = data.signature;
            if (document.body.dataset.liveReload === 'true') this.pending = true;
        }
        if (this.pending) this.reload();
    },

    updateBadge(count) {
        const badge = document.getElementById('navErrorCount');
        if (!badge) return;
        badge.textContent = count;
        badge.classList.toggle('hidden', !(count > 0));
    },

    reload() {
        if (this.userIsBusy()) {
            this.showBanner();
            return;
        }
        // Reloaded by the page, not by the user: the server does not count it as activity
        document.cookie = 'errorengine_background=1; path=/; SameSite=Lax';
        location.reload();
    },

    userIsBusy() {
        if (document.hidden) return false;
        // Selected text (e.g. a code to copy)
        const selection = window.getSelection ? window.getSelection().toString() : '';
        if (selection) return true;
        // An error detail is open
        if (document.querySelector('.expandable-trigger[aria-expanded="true"]')) return true;
        // A field or a menu in use
        const active = document.activeElement;
        return !!active && ['INPUT', 'SELECT', 'TEXTAREA'].includes(active.tagName);
    },

    showBanner() {
        if (document.getElementById('liveUpdateBanner')) return;
        const main = document.querySelector('.main-content');
        if (!main) return;
        const banner = document.createElement('div');
        banner.id = 'liveUpdateBanner';
        banner.className = 'alert alert-info';
        banner.setAttribute('role', 'status');
        banner.innerHTML = `
            <i class="alert-icon bi bi-arrow-repeat"></i>
            <div class="alert-content">Active errors have changed.</div>
            <button type="button" class="btn btn-sm btn-primary">Refresh</button>`;
        banner.querySelector('button').addEventListener('click', () => location.reload());
        main.insertBefore(banner, main.firstChild);
    }
};

// --- Actions of the pages ---
// A button says what it does in data-action, a field what its change does in data-change: no JavaScript in the
// HTML, which the Content-Security-Policy of the pages refuses. The values an action needs are data- attributes of
// the same element. A page with actions of its own adds them from its file in static/js/pages.

const actions = {
    'modal-open': el => modal.open(el.dataset.modal),
    'modal-close': () => modal.close(),
    'submit-form': el => el.form.submit(),
    'pause-start': () => notificationPause.start(Number(document.getElementById('pauseMinutes').value)),
    'pause-resume': () => notificationPause.resume(),
    'query-run': el => queryManager.run(Number(el.dataset.queryId)),
    'query-toggle': el => queryManager.toggle(Number(el.dataset.queryId)),
    'error-expand': el => errorExpander.toggle(el, el.dataset.errorId),
    'error-resolve': el => errorManager.resolve(Number(el.dataset.errorId)),
    'error-reopen': el => errorManager.setState(Number(el.dataset.errorId), null),
    'error-assign': el => errorManager.assign(Number(el.dataset.errorId), el.dataset.assignedTo),
    'error-ignore': el => errorManager.ignore(Number(el.dataset.errorId)),
    'email-test': () => sendTestEmail(),
    'cleanup-run': () => settingsPage.runCleanup(),
    'rule-new': () => routingManager.openModal(),
    'rule-edit': el => routingManager.edit(Number(el.dataset.ruleId)),
    'rule-delete': el => routingManager.delete(Number(el.dataset.ruleId)),
    'rule-save': () => routingManager.save(),
    'rules-test': () => routingManager.test(),
    'rules-test-typed': () => routingManager.testTyped(),
    'condition-add': () => routingManager.addConditionRow(),
    'condition-remove': el => {
        el.closest('.condition-row').remove();
        routingManager.updateConditionsHint();
    }
};

document.addEventListener('click', (event) => {
    const element = event.target.closest('[data-action]');
    if (element && actions[element.dataset.action]) actions[element.dataset.action](element, event);
});

document.addEventListener('change', (event) => {
    const element = event.target.closest('[data-change]');
    if (element && actions[element.dataset.change]) actions[element.dataset.change](element, event);
});

// --- Start-up ---

document.addEventListener('DOMContentLoaded', () => {
    sidebar.init();
    liveUpdates.init();
    clock.init();
    nextCheckTimer.init();
    dayPicker.init();
    sourceToggle.init();
    settingsPage.init();

    document.querySelectorAll('form[data-validate]').forEach(form => {
        validator.setupForm(form);
    });

    document.querySelectorAll('.alert-dismissible .alert-close').forEach(btn => {
        btn.addEventListener('click', () => {
            btn.closest('.alert').remove();
        });
    });
});
