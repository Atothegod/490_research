(() => {
    const callButton = $('voiceCall');
    const muteButton = $('voiceMute');
    const review = $('voiceReview');
    const summary = $('voiceSummary');
    const confirm = $('voiceConfirm');
    let call;
    let reviewChat;
    let confirming = false;
    const transcriptWrites = new WeakMap();
    const voiceSaveStatus = new WeakMap();
    const locationChecks = {
        nearby_shelters: 'ตรวจสถานะศูนย์พักพิง',
        nearby_water_levels: 'ตรวจระดับน้ำจาก ThaiWater',
        shelter_access_updates: 'ตรวจประกาศทางเข้า',
    };

    window.pauseVoiceForStaff = chat => {
        if (call?.chat === chat) end(call, 'เจ้าหน้าที่รับช่วงแล้ว กรุณาพิมพ์ต่อในแชต');
    };

    window.waitForVoiceTranscript = chat => transcriptWrites.get(chat);

    function setVoiceSaveStatus(chat, message) {
        voiceSaveStatus.set(chat, message);
        if (activeChat() === chat) window.renderVoiceSaveStatus();
    }

    window.renderVoiceSaveStatus = () => {
        const element = $('voiceSaveStatus');
        const message = voiceSaveStatus.get(activeChat()) || '';
        element.textContent = message;
        element.hidden = !message;
    };

    async function writeVoiceTranscript(payload) {
        for (let attempt = 0; attempt < 2; attempt++) {
            try {
                const response = await fetch('/api/chat/voice-transcript/', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf()},
                    body: JSON.stringify(payload),
                });
                if (response.ok) return await response.json();
                if (response.status < 500) {
                    const reasons = {
                        400: 'ข้อมูลถอดเสียงไม่ถูกต้อง',
                        403: 'เซสชันหมดอายุหรือไม่ได้รับอนุญาต กรุณาเปิดแชตใหม่หลังจบสาย',
                        404: 'ไม่พบบทสนทนาสำหรับสายนี้',
                    };
                    return {error: reasons[response.status] || 'เซิร์ฟเวอร์ปฏิเสธข้อความจากสาย'};
                }
            } catch {
                // Retry the same message ID if the connection or response body was interrupted.
            }
            if (attempt === 0) await new Promise(resolve => setTimeout(resolve, 500));
        }
        return {error: 'เชื่อมต่อเซิร์ฟเวอร์ไม่ได้หลังลองส่งอีกครั้ง'};
    }

    function ingestTranscript(chat, role, content, {afterPin = false} = {}) {
        const pin = chat.pin;
        const messageId = crypto.randomUUID();
        const write = (transcriptWrites.get(chat) || Promise.resolve()).then(async () => {
            const data = await writeVoiceTranscript({
                conversation_id: chat.conversationId, role, content, pin, message_id: messageId,
            });
            if (data.error) {
                setVoiceSaveStatus(chat, data.error + ' ข้อความนี้ยังอยู่ในแชตบนเครื่องของคุณ');
                return;
            }
            chat.conversationId = data.conversation_id;
            chat.voiceDraft = data.draft;
            if (data.human_handled) {
                chat.humanHandled = true;
                showStaffState(chat);
            }
            if (data.case) chat.incident = data.case;
            if (afterPin && data.needs_vulnerability_followup && call?.chat === chat &&
                !call.vulnerabilityPrompted && !call.locationLookupWaiting && !call.pendingPinUpdate) {
                call.vulnerabilityPrompted = true;
                const update = {realtimeInput: {text:
                    'พิกัดบันทึกแล้ว และยังไม่มีคำตอบเรื่องกลุ่มเปราะบาง ให้ถามเพียงครั้งเดียวว่ามีเด็กเล็ก ' +
                    'ผู้สูงอายุ ผู้พิการ ผู้ป่วยติดเตียง หรือผู้บาดเจ็บหรือไม่ แล้วรอผู้ใช้ตอบ ไม่ต้องทวนพิกัดหรือเปิดร่าง'}};
                if (call.micBlocked) call.pendingPinUpdate = update;
                else sendVoiceContext(call, update);
            }
            save();
            if (activeChat() === chat) {
                renderCaseSummary(chat);
                if (data.extraction_failed) setVoiceSaveStatus(chat, 'บันทึกข้อความแล้ว แต่ยังสรุปร่างเคสไม่ได้');
            }
        }).catch(() => {
            setVoiceSaveStatus(chat, 'อัปเดตหน้าจอจากผลบันทึกข้อความไม่ได้');
        });
        transcriptWrites.set(chat, write);
    }

    function clearReview() {
        reviewChat = undefined;
        summary.value = '';
        review.hidden = true;
        const message = review.closest('.voice-review-message');
        $('voiceReviewStorage').appendChild(review);
        message?.remove();
    }

    window.renderVoiceReview = () => {
        if (review.hidden || reviewChat !== activeChat()) return;
        const bubble = appendMessage('assistant', '');
        bubble.classList.add('location-request');
        bubble.parentElement.classList.add('voice-review-message');
        bubble.appendChild(review);
    };

    function status(message) {
        const element = $('voiceStatus');
        if (element.textContent !== message) element.textContent = message;
        element.hidden = !message;
    }

    function send(session, message) {
        if (session.socket?.readyState === WebSocket.OPEN) {
            session.socket.send(JSON.stringify(message));
        }
    }

    function updateMicrophone(session) {
        const open = Boolean(session.ready && !session.muted && !session.micBlocked && !session.savingReceipt);
        for (const track of session.stream.getAudioTracks()) track.enabled = open;
        muteButton.disabled = session.micBlocked;
        confirm.disabled = confirming || session.micBlocked;
    }

    function sendVoiceContext(session, message) {
        blockMicrophone(session, 'นทีกำลังเตรียมคำตอบ');
        send(session, message);
    }

    window.notifyVoicePin = (chat, {record = true} = {}) => {
        if (!call?.ready || call.chat !== chat) return false;
        const {latitude, longitude, landmark} = chat.pin;
        const pinKey = JSON.stringify([latitude, longitude, landmark]);
        if (call.pinKey === pinKey) return true;
        call.pinKey = pinKey;
        if (record) ingestTranscript(chat, 'user', landmark ? `จุดเกิดเหตุ: ${landmark}` : 'ผู้ใช้ส่งหมุดจุดเกิดเหตุแล้ว', {afterPin: !call.locationLookupWaiting});
        if (!call.locationLookupWaiting) {
            send(call, {clientContent: {
                turns: [{role: 'user', parts: [{text:
                    'สถานะจากหน้าจอ: มีหมุดจุดเกิดเหตุที่ผู้ใช้บันทึกแล้ว ' +
                    'ถ้าคำถามถัดไปต้องใช้พิกัด ให้เรียกเครื่องมือค้นตามหมุดนี้โดยไม่ขอพิกัดซ้ำ'}]}],
                turnComplete: false,
            }});
            return true;
        }
        call.locationLookupWaiting = false;
        const update = {realtimeInput: {text:
            `หมุดล่าสุดสำหรับเหตุเดิมพร้อมใช้แล้ว${landmark ? ` จุดสังเกต: ${landmark}` : ''} ` +
            'ทำเฉพาะคำขอค้นข้อมูลพื้นที่ที่ผู้ใช้ถามไว้และยังไม่ได้ตอบ ตอบผลครั้งเดียว ไม่ต้องทวนหมุด'}};
        if (call.micBlocked) call.pendingPinUpdate = update;
        else sendVoiceContext(call, update);
        return true;
    };

    function blockMicrophone(session, message = 'นทีกำลังพูด รอให้พูดจบก่อนนะคะ') {
        clearTimeout(session.micResumeTimer);
        session.assistantTurn = true;
        if (!session.micBlocked) {
            session.micBlocked = true;
            updateMicrophone(session);
        }
        status(message);
    }

    function resumeMicrophoneAfterPlayback(session) {
        if (call !== session || !session.micBlocked || session.assistantTurn || session.playing.size) return;
        clearTimeout(session.micResumeTimer);
        // Allow for the audio device's playback latency and residual speaker echo.
        const delay = ((session.audio.outputLatency || 0) + (session.audio.baseLatency || 0)) * 1000 + 120;
        session.micResumeTimer = setTimeout(() => {
            if (call !== session || session.assistantTurn || session.playing.size) return;
            if (session.pendingPinUpdate) {
                const update = session.pendingPinUpdate;
                delete session.pendingPinUpdate;
                sendVoiceContext(session, update);
                return;
            }
            session.micAcceptAfter = session.audio.currentTime;
            session.micBlocked = false;
            updateMicrophone(session);
            status(session.muted ? 'ปิดไมค์อยู่' : 'พูดต่อได้เลย');
        }, delay);
    }

    function stopPlayback(session) {
        for (const source of session.playing) source.stop();
        session.playing.clear();
        session.playAt = 0;
    }

    function updateTranscriptPreview(session, role) {
        if (activeChat() !== session.chat) return;
        const text = session.transcript[role].trim();
        let bubble = session.preview[role];
        if (!text) {
            bubble?.parentElement.remove();
            delete session.preview[role];
            return;
        }
        if (!bubble?.isConnected) {
            bubble = session.preview[role] = appendMessage(role, text);
        } else {
            bubble.textContent = text;
        }
        scrollBottom();
    }

    window.renderVoiceTranscript = () => {
        if (!call) return;
        updateTranscriptPreview(call, 'user');
        updateTranscriptPreview(call, 'assistant');
        renderVoiceChecks(call);
    };

    function renderVoiceChecks(session) {
        if (activeChat() !== session.chat) return;
        let bubble = session.checkBubble;
        if (!session.checkActivity.steps.size) {
            bubble?.parentElement.remove();
            return;
        }
        if (!bubble?.isConnected) {
            bubble = session.checkBubble = appendMessage('assistant', '');
        }
        renderLiveActivity(session.checkActivity, bubble);
        scrollBottom();
    }

    function appendTranscript(session, role) {
        const content = session.transcript[role].trim();
        session.transcript[role] = '';
        updateTranscriptPreview(session, role);
        const checks = role === 'assistant' ? [...session.checkActivity.steps.values()].filter(step => step.detail) : [];
        if (role === 'assistant') {
            session.checkActivity.steps.clear();
            renderVoiceChecks(session);
        }
        if (!content && !checks.length) return;
        const normalize = text => text.normalize('NFC').replace(/[\s\p{P}]/gu, '');
        if (role === 'user') {
            session.lastAssistantText = '';
            session.locationLookupWaiting = false;
        } else if (!checks.length && content) {
            const normalized = normalize(content);
            if (session.lastAssistantText === normalized ||
                (normalized.length >= 60 && session.lastAssistantText?.startsWith(normalized))) return;
            session.lastAssistantText = normalized;
        }
        session.chat.messages.push({role, content, ...(checks.length && {
            answerChecks: checks, checksCollapsed: session.checkActivity.checksCollapsed,
        })});
        if (content) ingestTranscript(session.chat, role, content);
        if (role === 'user' && session.chat.title === 'แชตใหม่') {
            session.chat.title = content.slice(0, 40);
        }
        save();
        if (activeChat() === session.chat) render();
    }

    function end(session, message) {
        if (call !== session) return;
        call = undefined;
        clearTimeout(session.timeout);
        clearTimeout(session.micResumeTimer);
        session.socket?.close();
        session.stream?.getTracks().forEach(track => track.stop());
        session.mic?.disconnect();
        stopPlayback(session);
        session.audio?.close();
        delete callButton.dataset.active;
        $('openChatLocation').classList.remove('voice-pin-action');
        callButton.setAttribute('aria-label', 'โทรหา Agent');
        callButton.title = 'โทรหา Agent';
        muteButton.hidden = true;
        muteButton.disabled = false;
        confirm.disabled = confirming;
        muteButton.textContent = 'ปิดไมค์';
        muteButton.setAttribute('aria-pressed', 'false');
        status(message);
        appendTranscript(session, 'user');
        appendTranscript(session, 'assistant');
    }

    function play(session, audio) {
        if (!audio.mimeType?.startsWith('audio/pcm') || !audio.data) return;
        const binary = atob(audio.data);
        const bytes = Uint8Array.from(binary, character => character.charCodeAt(0));
        const pcm = new DataView(bytes.buffer);
        const rate = Number(audio.mimeType.match(/rate=(\d+)/)?.[1] || 24000);
        const buffer = session.audio.createBuffer(1, bytes.length / 2, rate);
        const samples = buffer.getChannelData(0);
        for (let index = 0; index < samples.length; index++) {
            samples[index] = pcm.getInt16(index * 2, true) / 32768;
        }
        const source = session.audio.createBufferSource();
        source.buffer = buffer;
        source.connect(session.audio.destination);
        source.onended = () => {
            session.playing.delete(source);
            resumeMicrophoneAfterPlayback(session);
        };
        session.playing.add(source);
        const start = Math.max(session.audio.currentTime + 0.025, session.playAt);
        source.start(start);
        session.playAt = start + buffer.duration;
    }

    async function toolResult(session, {id, name, args}) {
        if (name === 'review_incident') {
            const draft = args?.summary;
            const shown = typeof draft === 'string' && draft.trim().length > 0
                && draft.length <= 4000 && review.hidden;
            if (shown) {
                session.quietReview = true;
                reviewChat = session.chat;
                summary.value = draft.trim();
                review.hidden = false;
                if (activeChat() === session.chat) render();
            }
            return {id, name, response: {shown}};
        }
        const pin = session.chat.pin;
        if (name === 'request_incident_location') {
            if (pin) return {id, name, response: {status: 'pin_available'}};
            if (activeChat() !== session.chat) return {id, name, response: {status: 'chat_not_open'}};
            if (session.locating) return {id, name, response: {status: 'locating'}};
            if (args?.use_current_location === true && navigator.geolocation && !session.chat.incident) {
                session.locating = true;
                const position = await new Promise(resolve => {
                    navigator.geolocation.getCurrentPosition(resolve, () => resolve(null), {timeout: 8000});
                });
                session.locating = false;
                if (call !== session || session.cancelledTools.has(id)) {
                    return {id, name, response: {status: 'cancelled'}};
                }
                if (session.chat.pin) return {id, name, response: {status: 'pin_available'}};
                if (position) {
                    const {latitude, longitude} = position.coords;
                    const currentPin = {latitude, longitude, landmark: ''};
                    appendTranscript(session, 'user');
                    for (const entry of session.chat.messages) {
                        if (entry.action === 'choose_location') entry.completed = true;
                    }
                    session.chat.pin = currentPin;
                    session.pinKey = JSON.stringify([latitude, longitude, currentPin.landmark]);
                    session.chat.messages.push({
                        role: 'user', content: 'จุดเกิดเหตุ: ตำแหน่งปัจจุบัน',
                        pin: currentPin, action: 'saved_location',
                    });
                    ingestTranscript(session.chat, 'user', 'จุดเกิดเหตุ: ตำแหน่งปัจจุบัน');
                    save();
                    if (activeChat() === session.chat) render();
                    return {id, name, response: {status: 'pin_saved'}};
                }
            }
            return {id, name, response: {status: showVoiceLocationOptions(session.chat)}};
        }
        if (!Object.hasOwn(locationChecks, name)) {
            return {id, name, response: {status: 'tool_unavailable'}};
        }
        if (!pin) {
            session.locationLookupWaiting = true;
            const location = activeChat() === session.chat
                ? showVoiceLocationOptions(session.chat) : 'chat_not_open';
            return {id, name, response: {status: 'location_unavailable', location_options: location}};
        }
        const step = {label: locationChecks[name], detail: ''};
        session.checkActivity.steps.set(name, step);
        renderVoiceChecks(session);
        let response = {status: 'tool_unavailable'};
        try {
            const result = await fetch(callButton.dataset.toolUrl, {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf()},
                body: JSON.stringify({latitude: pin.latitude, longitude: pin.longitude, tool: name}),
                signal: AbortSignal.timeout(12000),
            });
            if (result.ok) {
                const {check, ...evidence} = await result.json();
                step.detail = check?.detail;
                response = evidence;
            }
        } catch {
            // Leave a visible failure result for this check.
        }
        step.detail ||= 'ยังตรวจข้อมูลไม่ได้ในรอบนี้';
        if (call === session && session.checkActivity.steps.get(name) === step) renderVoiceChecks(session);
        return {id, name, response};
    }

    function showVoiceLocationOptions(chat) {
        if (chat.messages.some(entry => entry.action === 'choose_location' && !entry.completed)) {
            return 'already_requested';
        }
        requestIncidentLocation(chat);
        return 'requested';
    }

    function handleMessage(session, message) {
        if (message.setupComplete && !session.ready) {
            clearTimeout(session.timeout);
            session.ready = true;
            muteButton.hidden = false;
            if (!session.chat.pin) $('openChatLocation').classList.add('voice-pin-action');
            else window.notifyVoicePin(session.chat, {record: false});
            // Send previous messages as context, followed by a request to greet the caller.
            sendVoiceContext(session, {realtimeInput: {text: session.context}});
        }

        const content = message.serverContent;
        if (content) {
            const parts = content.modelTurn?.parts || [];
            const assistantOutput = content.outputTranscription?.text || parts.some(part => part.inlineData);
            if (assistantOutput && session.micBlocked && !session.assistantTurn) {
                // No new input could have reached the server while the previous answer is still playing.
                session.ignoreAssistantTurn = true;
            }
            if (content.interrupted) {
                session.transcript.assistant = '';
                updateTranscriptPreview(session, 'assistant');
            } else if (assistantOutput && !session.ignoreAssistantTurn) {
                blockMicrophone(session);
            }
            for (const [role, transcription] of [
                ['user', content.inputTranscription],
                ['assistant', content.outputTranscription],
            ]) {
                if (!transcription || (role === 'assistant'
                    && (content.interrupted || session.ignoreAssistantTurn || session.receiptReadback || session.quietReview))) continue;
                session.transcript[role] += transcription.text || '';
                if (role === 'user' && transcription.finished) appendTranscript(session, role);
                else updateTranscriptPreview(session, role);
            }
            if (!content.interrupted && !session.ignoreAssistantTurn && !session.quietReview) {
                for (const part of parts) {
                    if (part.inlineData) play(session, part.inlineData);
                }
            }
            if (content.turnComplete) {
                session.quietReview = false;
                appendTranscript(session, 'user');
                if (session.ignoreAssistantTurn) {
                    session.ignoreAssistantTurn = false;
                } else {
                    appendTranscript(session, 'assistant');
                    session.receiptReadback = false;
                    session.assistantTurn = false;
                    resumeMicrophoneAfterPlayback(session);
                }
            }
        }

        for (const id of message.toolCallCancellation?.ids || []) session.cancelledTools.add(id);
        const functions = message.toolCall?.functionCalls;
        if (functions?.length) {
            appendTranscript(session, 'user');
            blockMicrophone(session, 'นทีกำลังตรวจข้อมูล');
            Promise.all(functions.map(tool => toolResult(session, tool))).then(responses => {
                if (call !== session) return;
                const active = responses.filter(({id}) => !session.cancelledTools.delete(id));
                if (active.length) send(session, {toolResponse: {functionResponses: active}});
            });
        }
    }

    async function start() {
        if (busy || confirming) return;
        if (!navigator.mediaDevices?.getUserMedia || !window.AudioContext) {
            status('เบราว์เซอร์นี้เปิดไมค์ไม่ได้ กรุณาใช้ HTTPS หรือ localhost');
            return;
        }
        const chat = activeChat();
        const history = chat.messages.slice(-12).map(message =>
            `${message.role === 'user' ? 'ผู้ใช้' : 'ผู้ช่วย'}: ${message.content.slice(0, 500)}`
        ).join('\n');
        const locationContext = chat.pin
            ? `มีหมุดจุดเกิดเหตุแล้ว ใช้หมุดนี้เรียกเครื่องมือพื้นที่สำหรับเหตุเดิมได้ทันที${chat.pin.landmark ? ` จุดสังเกตที่ผู้ใช้ระบุ: ${chat.pin.landmark}` : ''}`
            : 'ยังไม่มีหมุดจุดเกิดเหตุ ให้ฟังรายละเอียดเหตุก่อน แล้วถามว่าผู้ใช้อยู่ที่จุดเกิดเหตุและอนุญาตให้ใช้ตำแหน่งปัจจุบันไหม';
        const caseContext = chat.incident
            ? `มีเคส ${chat.incident.case_reference || ''} แล้ว สถานะ ${chat.incident.status || ''} พูดเพียงว่าพร้อมคุยต่อ แล้วรอฟังคำถามโดยไม่อ่านเลขเคสซ้ำ`
            : 'เริ่มสายโดยทักทายสั้น ๆ แล้วถามข้อมูลที่ยังขาด';
        const session = {
            chat, playing: new Set(), playAt: 0, transcript: {user: '', assistant: ''}, preview: {},
            micAcceptAfter: 0,
            cancelledTools: new Set(),
            checkActivity: {steps: new Map(), label: 'นทีกำลังตรวจสอบ', checksCollapsed: false},
            context: `ประวัติการสนทนา\n${history}\n${locationContext}\n${caseContext}`,
        };
        call = session;
        callButton.dataset.active = 'true';
        callButton.setAttribute('aria-label', 'วางสาย');
        callButton.title = 'วางสาย';
        status('กำลังเปิดไมค์และเชื่อมต่อ…');
        try {
            session.audio = new AudioContext();
            await session.audio.resume();
            if (call !== session) return;
            const stream = await navigator.mediaDevices.getUserMedia({
                audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true},
            });
            if (call !== session) {
                stream.getTracks().forEach(track => track.stop());
                return;
            }
            session.stream = stream;
            updateMicrophone(session);
            await session.audio.audioWorklet.addModule(callButton.dataset.workletUrl);
            if (call !== session) return;
            const response = await fetch(callButton.dataset.tokenUrl, {
                method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf()},
                body: JSON.stringify({conversation_id: chat.conversationId}),
            });
            const data = await response.json();
            if (call !== session) return;
            if (!response.ok) throw new Error(data.error || 'เปิดสายไม่ได้');
            const url = 'wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContentConstrained';
            const socket = session.socket = new WebSocket(`${url}?access_token=${encodeURIComponent(data.token)}`);
            socket.binaryType = 'arraybuffer';
            socket.onopen = () => send(session, {setup: data.setup});
            socket.onmessage = event => {
                if (call !== session) return;
                try {
                    const payload = typeof event.data === 'string' ? event.data : new TextDecoder().decode(event.data);
                    handleMessage(session, JSON.parse(payload));
                } catch {
                    end(session, 'เกิดข้อผิดพลาดระหว่างโทร กรุณาลองใหม่หรือพิมพ์ต่อ');
                }
            };
            socket.onclose = event => {
                const message = event.code === 1000
                    ? 'สายสิ้นสุดแล้ว คุณโทรใหม่หรือพิมพ์ต่อได้'
                    : `การเชื่อมต่อสายเสียงสิ้นสุด (รหัส ${event.code}) พิมพ์ต่อในแชตหรือโทรใหม่ได้`;
                end(session, message);
            };
            socket.onerror = () => {
                if (call === session) status('สายเสียงมีปัญหาในการเชื่อมต่อ');
            };
            session.timeout = setTimeout(() => end(session, 'เชื่อมต่อสายไม่สำเร็จ กรุณาลองใหม่'), 12000);

            const input = session.audio.createMediaStreamSource(stream);
            session.mic = new AudioWorkletNode(session.audio, 'voice-microphone', {numberOfOutputs: 0});
            session.mic.port.onmessage = ({data: {buffer, capturedAt}}) => {
                if (call !== session || !session.ready || session.muted || session.micBlocked || session.savingReceipt
                    || capturedAt < session.micAcceptAfter) return;
                if (socket.bufferedAmount > 128000) {
                    end(session, 'การเชื่อมต่อช้าเกินไป กรุณาโทรใหม่หรือพิมพ์ต่อ');
                    return;
                }
                const bytes = new Uint8Array(buffer);
                const audio = {mimeType: 'audio/pcm;rate=16000', data: btoa(String.fromCharCode(...bytes))};
                send(session, {realtimeInput: {audio}});
            };
            input.connect(session.mic);
        } catch (error) {
            end(session, error.name === 'NotAllowedError' ? 'กรุณาอนุญาตใช้ไมค์ก่อนโทร' : (error.message || 'เปิดสายไม่ได้'));
        }
    }

    callButton.onclick = () => call ? end(call, 'วางสายแล้ว') : start();
    muteButton.onclick = () => {
        if (!call?.ready || call.micBlocked) return;
        call.muted = !call.muted;
        updateMicrophone(call);
        if (call.muted) send(call, {realtimeInput: {audioStreamEnd: true}});
        if (!call.muted) call.micAcceptAfter = call.audio.currentTime;
        status(call.muted ? 'ปิดไมค์อยู่' : 'พูดต่อได้เลย');
        muteButton.setAttribute('aria-pressed', String(call.muted));
        muteButton.textContent = call.muted ? 'เปิดไมค์' : 'ปิดไมค์';
    };
    $('voiceDiscard').onclick = clearReview;
    confirm.onclick = async () => {
        if (reviewChat !== activeChat() || busy || confirming || call?.micBlocked || !summary.value.trim()) return;
        const reviewOwner = reviewChat;
        confirming = true;
        confirm.disabled = true;
        $('voiceDiscard').disabled = true;
        const session = call?.ready && call.chat === reviewOwner ? call : null;
        if (session) {
            session.savingReceipt = true;
            updateMicrophone(session);
        }
        try {
            const result = await sendMessage(summary.value.trim());
            if (!result?.incident_id) return;
            clearReview();
            if (activeChat() !== reviewOwner) return;
            status('บันทึกเหตุแล้ว');
            if (session && call === session && result.case_reference) {
                session.receiptReadback = true;
                sendVoiceContext(session, {realtimeInput: {text:
                    `ระบบบันทึกเคสสำเร็จแล้ว เลขรับแจ้ง ${result.case_reference} ` +
                    'พูดแจ้งว่ารับเรื่องแล้วและอ่านเลขรับแจ้งนี้สั้น ๆ เพียงครั้งเดียว ' +
                    'ไม่ต้องทวนรายละเอียดเหตุ เบอร์โทร หรือถามคำถามต่อในรอบนี้'}});
            }
        } finally {
            if (session && call === session) {
                session.savingReceipt = false;
                session.micAcceptAfter = session.audio.currentTime;
                updateMicrophone(session);
            }
            confirming = false;
            confirm.disabled = Boolean(call?.micBlocked);
            $('voiceDiscard').disabled = false;
        }
    };

    // The voice session belongs to the chat from which the user called.
    for (const name of ['newChat', 'switchChat']) {
        const navigate = window[name];
        window[name] = (...args) => {
            if (call) end(call, '');
            navigate(...args);
            if (reviewChat !== activeChat()) clearReview();
        };
    }
    window.addEventListener('pagehide', () => {
        if (call) end(call, '');
    });
})();
