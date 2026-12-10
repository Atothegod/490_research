(() => {
    if (document.querySelector('[data-refresh-plan]')) {
        setTimeout(() => { if (!document.hidden) location.reload(); }, 8000);
        document.addEventListener('visibilitychange', () => { if (!document.hidden) location.reload(); });
    }
    const container = document.getElementById('operations-map');
    if (!container) return;
    const unavailable = () => {
        container.classList.add('map-unavailable');
        container.textContent = 'เปิดแผนที่ไม่ได้ ดูข้อมูลจากรายการและตารางในหน้านี้ได้';
        const playback = container.parentElement.querySelector('.playback');
        if (playback) playback.hidden = true;
    };
    if (!window.maplibregl) {
        unavailable();
        return;
    }
    const read = id => JSON.parse(document.getElementById(id)?.textContent || '[]');
    const markers = read('operation-markers');
    const lines = read('operation-lines');
    const bounds = new maplibregl.LngLatBounds();
    const canvas = document.createElement('div');
    canvas.style.height = '100%';
    container.replaceChildren(canvas);
    let map;
    try {
        map = new maplibregl.Map({
            container: canvas,
            style: 'https://tiles.openfreemap.org/styles/liberty',
            center: [100.59, 7.22], zoom: 9,
            maxBounds: [[97, 4], [104, 10]],
        });
    } catch {
        unavailable();
        return;
    }
    map.addControl(new maplibregl.NavigationControl({showCompass: false}), 'top-right');
    const loadingTimer = setTimeout(() => {
        map.remove();
        unavailable();
    }, 12000);
    map.on('load', () => {
        clearTimeout(loadingTimer);
        for (const row of markers) {
            const point = [Number(row.longitude), Number(row.latitude)];
            bounds.extend(point);
            const name = row.tambon || row.amphoe;
            const element = document.createElement(name ? 'a' : 'span');
            element.className = 'map-count' + (row.priority === 'CRITICAL' ? ' critical-point' : '');
            element.textContent = name ? row.total : '•';
            if (name) {
                const params = new URLSearchParams({amphoe: row.amphoe});
                if (row.tambon) params.set('tambon', row.tambon);
                element.href = '?' + params;
                element.setAttribute('aria-label', name + ' ' + row.total + ' เคส');
            }
            new maplibregl.Marker({element}).setLngLat(point).addTo(map);
        }
        if (lines.length) addPlayback(map, lines, bounds);
        if (!bounds.isEmpty()) map.fitBounds(bounds, {padding: 45, maxZoom: 13, duration: 0});
    });

    function addPlayback(map, lines, bounds) {
        const features = lines.map(row => {
            bounds.extend(row.origin);
            bounds.extend(row.destination);
            return {type: 'Feature', geometry: {type: 'LineString', coordinates: row.geometry}};
        });
        const collection = count => ({type: 'FeatureCollection', features: features.slice(0, count)});
        map.addSource('plan-links', {type: 'geojson', data: collection(features.length)});
        map.addLayer({id: 'plan-roads', type: 'line', source: 'plan-links', paint: {
            'line-color': '#176491', 'line-width': 3,
        }});
        const button = document.getElementById('plan-play');
        const slider = document.getElementById('plan-frame');
        const progress = document.getElementById('plan-progress');
        let timer;
        const frame = count => {
            slider.value = count;
            progress.textContent = count + ' / ' + features.length + ' รายการ';
            map.getSource('plan-links').setData(collection(count));
        };
        const stop = () => {
            clearInterval(timer);
            timer = undefined;
            button.textContent = 'เล่นภาพแผน';
        };
        button.disabled = slider.disabled = false;
        slider.max = features.length;
        frame(features.length);
        slider.addEventListener('input', () => { stop(); frame(Number(slider.value)); });
        button.addEventListener('click', () => {
            if (timer !== undefined) {
                stop();
                return;
            }
            if (Number(slider.value) === features.length) frame(0);
            button.textContent = 'หยุด';
            timer = setInterval(() => {
                const next = Number(slider.value) + 1;
                frame(next);
                if (next === features.length) stop();
            }, 220);
        });
    }
})();
