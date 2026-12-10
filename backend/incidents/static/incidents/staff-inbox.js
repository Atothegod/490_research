(() => {
    const get = id => document.getElementById(id);
    const endpoint = get('staffInbox').dataset.threads;
    const list = get('inboxList'), feed = get('inboxFeed'), filter = get('inboxChannel');
    const form = get('inboxReply'), take = get('inboxTake'), release = get('inboxRelease');
    const input = form.elements.message, error = get('inboxError');
    const labels = {user: 'ผู้แจ้ง', assistant: 'นที', staff: 'เจ้าหน้าที่'};
    const date = new Intl.DateTimeFormat('th-TH', {dateStyle: 'short', timeStyle: 'short'});
    let selected, threads = [], messages = [], rendered, more = false, busy = false, refreshing = false;

    function element(tag, className, value) {
        const node = document.createElement(tag);
        node.className = className;
        node.textContent = value;
        return node;
    }

    async function request(url, options) {
        const response = await fetch(url, options);
        if (response.redirected) throw new Error('เซสชันหมดอายุ กรุณาเข้าสู่ระบบใหม่');
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'เปิดข้อมูลไม่สำเร็จ');
        return data;
    }

    function renderList() {
        const buttons = threads.map(thread => {
            const button = element('button', 'inbox-thread', '');
            button.type = 'button';
            button.setAttribute('aria-current', String(thread.id === selected?.id));
            const row = element('div', 'inbox-row', '');
            row.append(element('strong', '', thread.reference || thread.title),
                element('span', 'inbox-channel' + (thread.channel === 'LINE' ? ' line' : ''),
                    thread.channel === 'LINE' ? 'LINE' : 'เว็บ'));
            button.append(row, element('span', 'inbox-preview', thread.preview));
            if (thread.handled) button.append(element('small', 'inbox-preview', 'เจ้าหน้าที่ดูแล · ' + thread.handler));
            button.onclick = () => {
                if (selected?.id === thread.id) return;
                selected = thread;
                messages = [];
                more = false;
                rendered = undefined;
                input.value = '';
                error.textContent = '';
                get('inboxTitle').textContent = thread.reference || thread.title;
                get('inboxMode').textContent = '';
                form.hidden = take.hidden = release.hidden = true;
                feed.replaceChildren();
                renderList();
                loadThread(thread.id).catch(showError);
            };
            return button;
        });
        list.replaceChildren(...(buttons.length ? buttons : [element('p', '', 'ยังไม่มีบทสนทนา')]));
    }

    function renderFeed(preserve = false) {
        const priorHeight = feed.scrollHeight, priorTop = feed.scrollTop;
        const atEnd = priorHeight - priorTop - feed.clientHeight < 40;
        const nodes = messages.map(message => {
            const node = element('article', 'inbox-bubble ' + message.role, '');
            node.append(element('small', '', (labels[message.role] || message.role) + ' · ' +
                date.format(new Date(message.at))), element('p', '', message.content));
            return node;
        });
        if (more) {
            const older = element('button', 'inbox-button', 'ดูข้อความก่อนหน้า');
            older.type = 'button';
            older.onclick = async () => {
                older.disabled = true;
                const id = selected.id;
                try {
                    const data = await request(endpoint + id + '/?before=' + messages[0].id);
                    if (selected?.id !== id) return;
                    messages = [...data.messages, ...messages];
                    more = data.more;
                    renderFeed(true);
                } catch (err) { showError(err); older.disabled = false; }
            };
            nodes.unshift(older);
        }
        feed.replaceChildren(...nodes);
        feed.scrollTop = preserve ? priorTop + feed.scrollHeight - priorHeight : atEnd ? feed.scrollHeight : priorTop;
    }

    async function loadThread(id) {
        const data = await request(endpoint + id + '/');
        if (selected?.id !== id) return;
        get('inboxMode').textContent = data.handled ? 'เจ้าหน้าที่ดูแล · ' + data.handler : 'นทีกำลังดูแล';
        take.hidden = data.handled;
        release.hidden = form.hidden = !data.mine;
        const last = data.messages.at(-1)?.id;
        if (rendered === last) return;
        rendered = last;
        const first = data.messages[0]?.id;
        const earlier = messages.filter(item => item.id < first);
        messages = [...earlier, ...data.messages];
        more = data.more;
        renderFeed();
    }

    function showError(err) { error.textContent = err.message; }

    async function refresh() {
        if (refreshing || busy) return;
        refreshing = true;
        try {
            const channel = filter.value;
            const data = await request(endpoint + '?channel=' + encodeURIComponent(channel));
            if (channel !== filter.value) return;
            threads = data.threads;
            renderList();
            if (selected) await loadThread(selected.id);
        } catch (err) { showError(err); }
        finally { refreshing = false; }
    }

    async function action(name) {
        if (!selected || busy) return;
        const id = selected.id, text = input.value;
        busy = true;
        error.textContent = '';
        for (const button of [take, release, form.querySelector('button')]) button.disabled = true;
        try {
            await request(endpoint + id + '/action/', {
                method: 'POST', headers: {'X-CSRFToken': form.elements.csrfmiddlewaretoken.value},
                body: new URLSearchParams({action: name, message: text}),
            });
            if (name === 'reply' && selected?.id === id && input.value === text) input.value = '';
            await loadThread(id);
        } catch (err) { showError(err); }
        finally {
            busy = false;
            for (const button of [take, release, form.querySelector('button')]) button.disabled = false;
            refresh();
        }
    }

    filter.onchange = refresh;
    take.onclick = () => action('take');
    release.onclick = () => action('release');
    form.onsubmit = event => { event.preventDefault(); action('reply'); };
    refresh();
    setInterval(refresh, 4000);
})();
