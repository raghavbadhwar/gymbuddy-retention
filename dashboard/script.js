const chat = document.getElementById('chatContainer');
const input = document.getElementById('chatInput');
const chatForm = document.getElementById('chatForm');
const profileDialog = document.getElementById('profileDialog');
const profileForm = document.getElementById('profileForm');
const profileStatus = document.getElementById('profileStatus');
let busy = false;

function getDemoPhone() {
    let phone = sessionStorage.getItem('gymbuddy.demoPhone');
    if (!phone) {
        const digits = crypto.getRandomValues(new Uint8Array(12));
        phone = '999' + Array.from(digits, (digit) => digit % 10).join('');
        sessionStorage.setItem('gymbuddy.demoPhone', phone);
    }
    return phone;
}

const demoPhone = getDemoPhone();

function focusChat() {
    input.scrollIntoView({ block: 'center' });
    input.focus({ preventScroll: true });
}

function addMessage(type, text, actions = []) {
    const message = document.createElement('div');
    message.className = `message ${type}`;
    const body = document.createElement('div');
    text.split(/(\*[^*\n]+\*)/).forEach((part, index) => {
        if (index % 2 === 1) {
            const bold = document.createElement('strong');
            bold.textContent = part.slice(1, -1);
            body.append(bold);
        } else {
            body.append(document.createTextNode(part));
        }
    });
    body.className = 'message-body';
    message.append(body);

    if (actions.length) {
        const options = document.createElement('div');
        options.className = 'chat-options';
        for (const action of actions) {
            const button = document.createElement('button');
            button.type = 'button';
            button.textContent = action.title;
            if (action.description) {
                const detail = document.createElement('small');
                detail.textContent = action.description;
                button.append(detail);
            }
            button.addEventListener('click', () => sendMessage(action.id, action.title));
            options.append(button);
        }
        message.append(options);
    }
    chat.append(message);
    chat.scrollTop = chat.scrollHeight;
}

async function request(path, data) {
    const response = await fetch(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(data),
        signal: AbortSignal.timeout(45000),
    });
    if (!response.ok) throw new Error(`Request failed (${response.status})`);
    return response.json();
}

async function checkApiStatus() {
    const indicator = document.getElementById('statusBtn');
    const dot = indicator.querySelector('.status-dot');
    let label = 'API offline';
    let online = false;
    try {
        const response = await fetch('/health', { signal: AbortSignal.timeout(5000) });
        const health = await response.json();
        online = response.ok && health.dashboard_chat;
        label = online ? 'API online' : 'Demo unavailable';
    } catch {
        // The existing status label describes a connection failure.
    }
    dot.classList.toggle('online', online);
    dot.classList.toggle('offline', !online);
    indicator.replaceChildren(dot, document.createTextNode(label));
}

async function sendMessage(text = input.value.trim(), display = text) {
    if (!text || busy) return;
    busy = true;
    chatForm.querySelector('button').disabled = true;
    const previousOptions = [...chat.querySelectorAll('.chat-options button:not(:disabled)')];
    previousOptions.forEach((button) => { button.disabled = true; });
    addMessage('outgoing', display);
    input.value = '';

    const typing = document.createElement('div');
    typing.className = 'typing-indicator';
    typing.textContent = 'GymBuddy is replying…';
    chat.append(typing);
    chat.scrollTop = chat.scrollHeight;

    try {
        const data = await request('/api/v1/chat/message', { phone: demoPhone, message: text });
        typing.remove();
        addMessage('incoming', data.response, data.actions);
    } catch {
        typing.remove();
        addMessage('incoming', 'The demo could not reach GymBuddy. Please try again.');
        previousOptions.forEach((button) => { button.disabled = false; });
        if (!input.value && text === display) input.value = text;
        checkApiStatus();
    } finally {
        busy = false;
        chatForm.querySelector('button').disabled = false;
    }
}

function simulateCommand(command) {
    focusChat();
    sendMessage(command);
}

function openDocs() {
    window.open('/docs', '_blank', 'noopener');
}

function openProfile() {
    if (!busy) profileDialog.showModal();
}

function closeProfile() {
    profileDialog.close();
}

chatForm.addEventListener('submit', (event) => {
    event.preventDefault();
    sendMessage();
});

profileForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (busy) return;
    busy = true;
    const saveButton = profileForm.querySelector('[type=submit]');
    saveButton.disabled = true;
    profileStatus.textContent = 'Saving…';
    const details = Object.fromEntries(new FormData(profileForm));
    try {
        const data = await request('/api/v1/chat/onboard', { ...details, phone: demoPhone });
        chat.querySelectorAll('.chat-options button').forEach((button) => { button.disabled = true; });
        profileStatus.textContent = '';
        closeProfile();
        addMessage('incoming', data.plans_generated
            ? `Profile saved for ${data.profile.name}. Try *workout* or *diet* to see your plans.`
            : 'Profile saved. Try *workout* or *diet* to prepare a plan.');
        focusChat();
    } catch {
        profileStatus.textContent = 'Could not save your demo profile. Check the API and try again.';
    } finally {
        busy = false;
        saveButton.disabled = false;
    }
});

addMessage('incoming', 'Welcome to the GymBuddy demo. Try *classes*, *workout*, *diet*, or *help*.');
checkApiStatus();
setInterval(checkApiStatus, 30000);
