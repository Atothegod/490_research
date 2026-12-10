let locationSelection;

function renderIncidentPin() {
    const pin = activeChat()?.pin;
    $('status').textContent = pin ? (pin.landmark || 'บันทึกหมุดแล้ว') : 'ยังไม่มีหมุด';
    $('status').classList.toggle('ready', Boolean(pin));
    $('openChatLocation').textContent = pin ? 'แก้ไขหมุด' : 'ส่งตำแหน่ง';
}

function requestIncidentLocation(chat, text = 'ขอหมุดจุดเกิดเหตุด้วยค่ะ เลือกบนแผนที่หรือใช้ตำแหน่งปัจจุบันได้') {
    const last = chat.messages.at(-1);
    if (last?.action === 'choose_location' && !last.completed) {
        last.content = text;
    } else {
        for (const entry of chat.messages) {
            if (entry.action === 'choose_location') entry.completed = true;
        }
        chat.messages.push({role: 'assistant', content: text, action: 'choose_location'});
    }
    save();
    if (chat === activeChat()) render();
}

function resetLocationCard() {
    if (!locationSelection) return;
    locationSelection.map?.remove();
    locationSelection.card.remove();
    locationSelection.button.hidden = false;
    if (locationSelection.container) locationSelection.container.hidden = true;
    locationSelection = undefined;
}

function prepareLocationRender(chat) {
    if (locationSelection && (locationSelection.chat !== chat || locationSelection.message.completed)) {
        resetLocationCard();
    }
}

function openChatLocationEditor(chat) {
    if (!chat) return;
    const container = $('chatLocationEditor');
    if (locationSelection?.container === container && locationSelection.chat === chat) {
        locationSelection.card.scrollIntoView({block: 'nearest'});
        return;
    }
    resetLocationCard();
    const saved = chat.messages.findLast(entry => entry.action === 'saved_location' && !entry.completed);
    const entry = chat.pin ? saved || {action: 'saved_location'} : {action: 'choose_location'};
    container.hidden = false;
    openLocationCard(container, $('openChatLocation'), entry, chat, false, container);
    locationSelection.card.scrollIntoView({block: 'nearest'});
}

function addLocationAction(bubble, message, chat) {
    const editing = message.action === 'saved_location';
    if (message.completed || (editing && message !== chat.messages.findLast(entry => entry.action === 'saved_location'))) return;
    bubble.classList.add('location-request');
    const button = document.createElement('button');
    button.type = 'button';
    button.className = (editing ? 'secondary-button' : 'call-button') + ' location-action';
    button.textContent = editing ? 'แก้ไขหมุด' : 'ปักหมุดบนแผนที่';
    button.onclick = () => {
        resetLocationCard();
        openLocationCard(bubble, actions, message, chat);
    };
    const actions = document.createElement('div');
    actions.appendChild(button);
    if (!editing) {
        const current = document.createElement('button');
        current.type = 'button';
        current.className = 'call-button location-action';
        current.textContent = 'ใช้ตำแหน่งปัจจุบัน';
        current.onclick = () => {
            resetLocationCard();
            openLocationCard(bubble, actions, message, chat, true);
        };
        actions.prepend(current);
        button.classList.replace('call-button', 'secondary-button');
    }
    bubble.appendChild(actions);
    if (locationSelection?.message === message && !locationSelection.container) {
        locationSelection.button = actions;
        actions.hidden = true;
        bubble.appendChild(locationSelection.card);
    }
}

function openLocationCard(bubble, button, message, chat, useDeviceLocation = false, container = null) {
    const card = $('locationTemplate').content.firstElementChild.cloneNode(true);
    const mapElement = card.querySelector('.location-map');
    const status = card.querySelector('.location-status');
    const current = card.querySelector('[data-current]');
    const submit = card.querySelector('[type="submit"]');
    const landmark = card.querySelector('input');
    const editing = message.action === 'saved_location';
    const selection = {card, button, message, chat, container};
    card.querySelector('[data-close-location]').onclick = resetLocationCard;
    submit.textContent = editing ? 'บันทึกหมุดที่แก้ไข' : 'ส่งหมุด';
    locationSelection = selection;
    button.hidden = true;
    bubble.appendChild(card);

    function choose(latitude, longitude) {
        selection.pin = {latitude, longitude};
        if (selection.map) {
            selection.marker ??= new maplibregl.Marker().setLngLat([longitude, latitude]).addTo(selection.map);
            selection.marker.setLngLat([longitude, latitude]);
        }
        status.textContent = `หมุดที่เลือก ${latitude.toFixed(5)}, ${longitude.toFixed(5)}`;
        submit.disabled = false;
    }

    try {
        selection.map = new maplibregl.Map({
            container: mapElement,
            style: 'https://tiles.openfreemap.org/styles/liberty',
            center: chat.pin ? [chat.pin.longitude, chat.pin.latitude] : [100.47, 7.0],
            zoom: chat.pin ? 15 : 12,
        });
        selection.map.on('click', ({lngLat}) => {
            const point = lngLat.wrap();
            selection.manual = true;
            choose(point.lat, point.lng);
        });
    } catch {
        mapElement.hidden = true;
        status.textContent = 'เปิดแผนที่ไม่ได้ ลองใช้ตำแหน่งปัจจุบันค่ะ';
    }
    if (chat.pin) {
        choose(chat.pin.latitude, chat.pin.longitude);
        landmark.value = chat.pin.landmark || '';
    }

    function useCurrentLocation(automatic = false) {
        if (!navigator.geolocation) {
            status.textContent = 'อุปกรณ์นี้อ่านตำแหน่งปัจจุบันไม่ได้';
            return;
        }
        current.disabled = true;
        status.textContent = 'กำลังอ่านตำแหน่งปัจจุบัน…';
        navigator.geolocation.getCurrentPosition(({coords}) => {
            if (selection !== locationSelection) return;
            current.disabled = false;
            if (automatic && selection.manual) return;
            choose(coords.latitude, coords.longitude);
            selection.map?.jumpTo({center: [coords.longitude, coords.latitude], zoom: 16});
        }, () => {
            if (selection !== locationSelection) return;
            current.disabled = false;
            if (!automatic || !selection.manual) {
                status.textContent = 'อ่านตำแหน่งปัจจุบันไม่ได้ แตะเลือกบนแผนที่ได้ค่ะ';
            }
        }, {timeout: 10000});
    }
    current.onclick = () => useCurrentLocation();
    if (useDeviceLocation) useCurrentLocation(true);

    card.onsubmit = async event => {
        event.preventDefault();
        if (!selection.pin || chat !== activeChat() || busy) return;
        const pin = {...selection.pin, landmark: landmark.value.trim()};
        const description = pin.landmark || `${pin.latitude.toFixed(5)}, ${pin.longitude.toFixed(5)}`;
        const content = `จุดเกิดเหตุ: ${description}`;
        let acknowledgement;
        if (editing && (chat.incident || chat.savedIncidentPin)) {
            busy = true;
            submit.disabled = true;
            try {
                const response = await fetch('/api/chat/', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf()},
                    body: JSON.stringify({
                        latitude: pin.latitude, longitude: pin.longitude, location_hint: pin.landmark,
                        conversation_id: chat.conversationId, update_incident_pin: true,
                        message: content,
                    }),
                });
                const data = await response.json();
                if (!response.ok) throw Error(data.error || 'แก้ไขหมุดไม่สำเร็จ');
                acknowledgement = data.reply;
            } catch (error) {
                status.textContent = error.message;
                return;
            } finally {
                busy = false;
                submit.disabled = false;
            }
        }
        chat.pin = pin;
        for (const entry of chat.messages) {
            if (entry.action === 'choose_location') entry.completed = true;
        }
        if (editing && chat.messages.includes(message)) Object.assign(message, {content, pin});
        else chat.messages.push({role: 'user', content, pin, action: 'saved_location'});
        notifyVoicePin(chat, {record: !acknowledgement});
        if (acknowledgement) chat.messages.push({role: 'assistant', content: acknowledgement});
        save();
        if (chat === activeChat()) {
            resetLocationCard();
            render();
            if (chat.pendingReport) sendMessage(undefined, true);
        }
    };
    scrollBottom();
}
