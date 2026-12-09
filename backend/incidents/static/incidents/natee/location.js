let locationSelection;

function renderIncidentPin() {
    const pin = activeChat()?.pin;
    $('status').textContent = pin ? (pin.landmark || 'บันทึกหมุดแล้ว') : 'ยังไม่มีหมุด';
    $('status').classList.toggle('ready', Boolean(pin));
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
    locationSelection = undefined;
}

function prepareLocationRender(chat) {
    if (locationSelection && (locationSelection.chat !== chat || locationSelection.message.completed)) {
        resetLocationCard();
    }
}

function addLocationAction(bubble, message, chat) {
    if (message.completed) return;
    bubble.classList.add('location-request');
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'call-button location-action';
    button.textContent = 'เลือกจุดเกิดเหตุ';
    button.onclick = () => {
        resetLocationCard();
        openLocationCard(bubble, button, message, chat);
    };
    bubble.appendChild(button);
    if (locationSelection?.message === message) {
        locationSelection.button = button;
        button.hidden = true;
        bubble.appendChild(locationSelection.card);
    }
}

function openLocationCard(bubble, button, message, chat) {
    const card = $('locationTemplate').content.firstElementChild.cloneNode(true);
    const mapElement = card.querySelector('.location-map');
    const status = card.querySelector('.location-status');
    const current = card.querySelector('[data-current]');
    const submit = card.querySelector('[type="submit"]');
    const landmark = card.querySelector('input');
    const selection = {card, button, message, chat};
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

    current.onclick = () => {
        if (!navigator.geolocation) {
            status.textContent = 'อุปกรณ์นี้อ่านตำแหน่งปัจจุบันไม่ได้';
            return;
        }
        current.disabled = true;
        status.textContent = 'กำลังอ่านตำแหน่งปัจจุบัน…';
        navigator.geolocation.getCurrentPosition(({coords}) => {
            if (selection !== locationSelection) return;
            choose(coords.latitude, coords.longitude);
            selection.map?.jumpTo({center: [coords.longitude, coords.latitude], zoom: 16});
            current.disabled = false;
        }, () => {
            if (selection !== locationSelection) return;
            status.textContent = 'อ่านตำแหน่งปัจจุบันไม่ได้ แตะเลือกบนแผนที่ได้ค่ะ';
            current.disabled = false;
        }, {timeout: 10000});
    };

    card.onsubmit = event => {
        event.preventDefault();
        if (!selection.pin || chat !== activeChat() || busy) return;
        chat.pin = {...selection.pin, landmark: landmark.value.trim()};
        for (const entry of chat.messages) {
            if (entry.action === message.action) entry.completed = true;
        }
        const description = chat.pin.landmark || `${chat.pin.latitude.toFixed(5)}, ${chat.pin.longitude.toFixed(5)}`;
        chat.messages.push({role: 'user', content: `ส่งหมุดจุดเกิดเหตุ: ${description}`});
        save();
        render();
        if (chat.pendingReport) sendMessage(undefined, true);
    };
    scrollBottom();
}
