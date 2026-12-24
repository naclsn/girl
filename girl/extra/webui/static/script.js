/*-*/; onload = function() { 'use strict'; fetch('-/sitelocal.json').then(r => r.json()).then(/** @param {{
    subpath: string,
    tags: string[],
    basic_auth_passwd: boolean,
    query_default_backrange: number,
    initial_search_tags: {all: string[], any: string[], none: string[]},
    notif_limit: number,
    notif_web_socket: boolean,
    app_name: string,
    favicon_path: string,
    allow_data: boolean,
    allow_replay: boolean,
    allow_inject: boolean,
}} config */ config => {

    function passwordRequired() {
        if (!config.basic_auth_passwd) return '';
        return passwordRequired._credentials
            || (passwordRequired._credentials = btoa(`:${prompt("babasdfbsa")}`));
    }
    passwordRequired._credentials = null;

    if (config.app_name.length) document.title = `${config.app_name} - ${document.title}`;

    /** @param {string} txt */
    function stableRandomColor(txt) {
        const hash = txt.split("").reduce((acc, cur) => ((acc << 5) - acc + cur.charCodeAt(0)) | 0, 0);
        return 'hsl(' + hash % 360 + ', 80%, 50%)';
    }

    /**
     * @param {RequestInfo | URL} input
     * @param {RequestInit | null | undefined} init
     */
    function cacheFetchJSON(input, init) {
        const cacheKey = 'string' !== typeof input && 'url' in input ? input.url : '' + input;
        const has = cacheFetchJSON.cache.get(cacheKey);
        if (has) return new Promise(res => res(has));
        return fetch(input, init).then(r => r.json()).then(r => (cacheFetchJSON.cache.set(r), r));
    }
    cacheFetchJSON.cache = new Map;

    /** @typedef {{id: string, runid: str, date: Date, tags: Set<string>}} Notif */

    class NotifListCE extends HTMLElement {
        static tag = 'notif-list';
        static template = document.getElementById(NotifListCE.tag);

        /** @type {TagComboBoxCE} */ tags_all;
        /** @type {TagComboBoxCE} */ tags_any;
        /** @type {TagComboBoxCE} */ tags_none;
        /** @type {HTMLButtonElement} */ force_search;
        /** @type {HTMLInputElement} */ min_date;
        /** @type {HTMLInputElement} */ max_date;
        /** @type {HTMLDivElement} */ list;
        /** @type {WebSocket?} */ socket = null;

        constructor() {
            super();
            this.attachShadow({ mode: 'open' }).appendChild(NotifListCE.template.content.cloneNode(true));

            this.tags_all = this.shadowRoot.getElementById('tags-all');
            this.tags_any = this.shadowRoot.getElementById('tags-any');
            this.tags_none = this.shadowRoot.getElementById('tags-none');
            this.force_search = this.shadowRoot.getElementById('force-search');
            this.min_date = this.shadowRoot.getElementById('min-date');
            this.max_date = this.shadowRoot.getElementById('max-date');
            this.list = this.shadowRoot.getElementById('list');

            if (config.notif_web_socket) {
                this.socket = new WebSocket(`${'https:' === location.protocol ? 'wss:' : 'ws:'}//${location.host}${config.subpath}/-/notif`);
                this.socket.onopen = _ => {
                    // we may have missed some notifs while dc...
                    if (this._attempts) this.forceSearch();
                    this._attempts = 0;
                }
                this.socket.onclose = e => 1000 === e.code || this.socketReconnect(e.code);
                this.socket.onerror = e => console.error(e);
                this.socket.onmessage = e => this.pushNotif(JSON.parse(e.data));
            }

            this.force_search.onclick = this.forceSearch.bind(this);

            setTimeout(() => {
                this.tags_all.onchange = this.tags_any.onchange = this.tags_none.onchange = _ => {
                    let count = 0;
                    for (const it of this.list.children) {
                        it.style.display = count < config.notif_limit && this._activeFilter(it.notif) ? '' : 'none';
                        count+= !it.style.display;
                    }
                    if (count < config.notif_limit) this.forceSearch()
                };
                this.forceSearch();
            }, 1);
        }

        _attempts = 0;
        socketReconnect() {
            // _attempts resets in onopen
            if (this.socket && this._attempts++ < 5) {
                if (1 == this._attempts) console.warn("ws dc, re");
                else console.warn("ws dc, re in 10s: " + this._attempts);
                setTimeout(() => {
                    const niw = new WebSocket(this.socket.url);
                    niw.onopen = this.socket.onopen;
                    niw.onclose = this.socket.onclose;
                    niw.onerror = this.socket.onerror;
                    niw.onmessage = this.socket.onmessage;
                    this.socket.onopen = this.socket.onclose = this.socket.onerror = this.socket.onmessage = null;
                    this.socket = niw;
                }, 1 == this._attempts ? 1 : 10000);
            } else console.error("could not reconnect");
        }

        /** @param {Notif} notif */
        _activeFilter(notif) {
            return (!this.min_date.valueAsDate || this.min_date.valueAsDate <= notif.date)
                && (!this.max_date.valueAsDate || notif.date <= this.max_date.valueAsDate)
                && this.tags_all.current_tags.isSubsetOf(notif.tags)
                && (!this.tags_any.current_tags.size || this.tags_any.current_tags.intersection(notif.tags).size || this.tags_any.current_tags.has(notif.runid))
                && !this.tags_none.current_tags.intersection(notif.tags).size;
        }

        pushNotif({ id, runid, ts, tags }) {
            const date = new Date(ts * 1000);
            // sort insert by date
            /** @type {NotifListItemCE} */
            let before = this.list.firstElementChild;
            while (before && date <= before.notif.date) {
                // deduplicate
                if (runid == before.notif.runid) return;
                before = before.nextElementSibling;
            }
            TagComboBoxCE.updateAllTags(tags);
            /** @type {NotifListItemCE} */
            const it = document.createElement(NotifListItemCE.tag);
            it.setNotif({ id, runid, date, tags: new Set(tags) });
            it.style.display = this._activeFilter(it.notif) ? '' : 'none';
            this.list.insertBefore(it, before);
            let visible = this.list.childElementCount - this.list.querySelectorAll('notif-list-item[style*=display]').length;
            // reached limit: remove 1 visible and all hidden after it
            if (config.notif_limit < visible) {
                while (this.list.lastElementChild && this.list.lastElementChild.style.display)
                    this.list.lastElementChild.remove();
                this.list.lastElementChild && this.list.lastElementChild.remove();
            }
        }

        forceSearch() {
            const url = new URL(`${location.origin}${config.subpath}/-/api/events`);
            const now = Date.now() / 1000;
            url.searchParams.append('min_ts', this.min_date.valueAsDate / 1000 || now - config.query_default_backrange);
            url.searchParams.append('max_ts', this.max_date.valueAsDate / 1000 || now);
            for (const tag of this.tags_all.current_tags) url.searchParams.append('all', tag);
            for (const tag of this.tags_any.current_tags) url.searchParams.append('any', tag);
            for (const tag of this.tags_none.current_tags) url.searchParams.append('none', tag);
            fetch(url).then(r => r.json()).then(/** @param {{[id: string]: any[]}} list */ list => Object
                .entries(list)
                .flatMap(([id, runs]) => runs.map(run => ({ id, ...run })))
                .sort((a, b) => a.ts - b.ts)
                .forEach(this.pushNotif.bind(this)));
        }
    }

    class TagPillCE extends HTMLElement {
        static tag = 'tag-pill';
        static template = document.getElementById(TagPillCE.tag);

        /** @type {string} */ tag;

        constructor() {
            super();
            this.attachShadow({ mode: 'open' }).appendChild(TagPillCE.template.content.cloneNode(true));
        }

        /** @param {string} tag */
        /** @param {TagComboBoxCE?} combo_box */
        setTag(tag, combo_box) {
            this.tag = tag;
            this.style.setProperty('--tag', stableRandomColor(tag));
            this.shadowRoot.append(tag);
            if (combo_box) this.onclick = e => {
                e.stopPropagation();
                combo_box.toggleTag(tag);
            };
        }
    }

    class TagComboBoxCE extends HTMLElement {
        static tag = 'tag-combo-box';
        static template = document.getElementById(TagComboBoxCE.tag);

        /** @type {HTMLInputElement} */ text;
        /** @type {HTMLDataListElement} */ datalist;
        /** @type {Set<string>} */ current_tags = new Set;

        /** @type {Set<string>} */ static all_known_tags = new Set;
        static _lazy_all_known_tags = () => {
            TagComboBoxCE._lazy_all_known_tags = null;
            fetch('-/api/tags').then(r => r.json()).then(TagComboBoxCE.updateAllTags);
        };
        /** @type {HTMLDataListElement[]} */ static _datalists_to_update = [];

        constructor() {
            super();
            this.attachShadow({ mode: 'open' }).appendChild(TagComboBoxCE.template.content.cloneNode(true));

            this.text = this.shadowRoot.getElementById('text');
            this.datalist = this.shadowRoot.getElementById('known-list');

            const peck = t => (TagComboBoxCE.all_known_tags.add(t), this.addTag(t))
            switch (this.id.split('-')[1]) {
                case 'all': config.initial_search_tags.all.forEach(peck); break;
                case 'any': config.initial_search_tags.any.forEach(peck); break;
                case 'none': config.initial_search_tags.none.forEach(peck); break;
            }

            this.text.onfocus = _ => TagComboBoxCE._lazy_all_known_tags && TagComboBoxCE._lazy_all_known_tags();
            TagComboBoxCE._datalists_to_update.push(this.datalist);
            this.text.parentElement.onclick = _ => this.text.focus();
            this.text.parentElement.onsubmit = e => {
                e.preventDefault();
                this.addTag(this.text.value);
                this.text.value = "";
            };
            this.text.onkeydown = e => {
                if ('Backspace' === e.key && !this.text.value.length && this.current_tags.size)
                    this.deleteTag(this.text.previousElementSibling.tag);
                if ('Tab' === e.key && this.text.value.length) {
                    e.preventDefault();
                    for (const tag of TagComboBoxCE.all_known_tags) if (tag.startsWith(this.text.value)) {
                        this.addTag(tag);
                        this.text.value = "";
                        break;
                    }
                }
            };
            this.text.oninput = _ => this.text.style.width = this.text.value.length + 'ch';
        }

        /** @param {string} tag */
        addTag(tag) {
            tag = tag.trim();
            if (!tag.length || this.current_tags.has(tag)) return;
            this.current_tags.add(tag);

            const pill = document.createElement(TagPillCE.tag);
            pill.setTag(tag, this);
            this.text.before(pill);
            this.dispatchEvent(new Event('change'));
        }

        /** @param {string} tag */
        deleteTag(tag) {
            if (!this.current_tags.has(tag)) return;
            this.current_tags.delete(tag);

            /** @type {TagPillCE} */
            let e = this.text;
            while ((e = e.previousElementSibling) && tag !== e.tag);
            e.remove();
            this.dispatchEvent(new Event('change'));
        }

        /** @param {string} tag */
        toggleTag(tag) {
            this.current_tags.has(tag) ? this.deleteTag(tag) : this.addTag(tag);
        }

        /** @param {string[]} add_tags */
        static updateAllTags(add_tags) {
            let hasnew = false;
            for (const tag of add_tags) {
                hasnew = hasnew || !TagComboBoxCE.all_known_tags.has(tag);
                TagComboBoxCE.all_known_tags.add(tag);
            }
            if (hasnew) for (const datalist of TagComboBoxCE._datalists_to_update) {
                datalist.innerHTML = '';
                for (const tag of TagComboBoxCE.all_known_tags)
                    datalist.appendChild(document.createElement('option')).value = tag;
            }
        }
    }

    class NotifListItemCE extends HTMLElement {
        static tag = 'notif-list-item';
        static template = document.getElementById(NotifListItemCE.tag);

        /** @type {Notif} */ notif;
        /** @type {HTMLElement} */ date;
        /** @type {HTMLElement} */ e_id;
        /** @type {HTMLElement} */ tags;

        constructor() {
            super();
            this.attachShadow({ mode: 'open' }).appendChild(NotifListItemCE.template.content.cloneNode(true));

            this.date = this.shadowRoot.getElementById('date');
            this.e_id = this.shadowRoot.getElementById('id');
            this.tags = this.shadowRoot.getElementById('tags');

            this.onclick = this.notifClicked.bind(this);
        }

        /** @param {Notif} notif */
        setNotif(notif) {
            this.notif = notif;
            this.title = notif.runid;

            this.style.setProperty('--runid', stableRandomColor(notif.runid));
            this.date.textContent = notif.date.toLocaleString();
            this.e_id.textContent = notif.id;

            for (const tag of notif.tags)
                this.tags.appendChild(document.createElement(TagPillCE.tag)).setTag(tag);
        }

        notifClicked() {
            const already = document.getElementById(`details--${this.notif.runid}`);
            if (already) return void already.remove();

            /** @type {NotifDetailsCE} */
            const det = document.createElement(NotifDetailsCE.tag);
            det.setSourceNotifItem(this);
            this.classList.add('selected');

            for (const sib of document.getElementById('main').children)
                if (sib.source.notif.date < this.notif.date)
                    return void sib.before(det);
            document.getElementById('main').appendChild(det);
        }
    }

    class NotifDetailsCE extends HTMLElement {
        static tag = 'notif-details';
        static template = document.getElementById(NotifDetailsCE.tag);

        /** @type {NotifListItemCE} */ source;
        /** @type {HTMLElement} */ runid;
        /** @type {HTMLDivElement} */ tags;
        /** @type {HTMLDetailElement} */ data;

        constructor() {
            super();
            this.attachShadow({ mode: 'open' }).appendChild(NotifDetailsCE.template.content.cloneNode(true));

            this.shadowRoot
                .getElementById('x')
                .onclick = this.remove.bind(this);

            this.runid = this.shadowRoot.getElementById('runid');
            this.tags = this.shadowRoot.getElementById('tags');
            this.data = this.shadowRoot.getElementById('data');

            this.data.ontoggle = _ => this._fetch_right_away = true;
        }

        remove() {
            if (this.source) this.source.classList.remove('selected');
            super.remove();
        }

        _fetch_right_away = false;
        _fetchData() {
            const pontoggle = this.data.ontoggle;
            this.data.ontoggle = null;
            if (!config.allow_data) this.data.appendChild(document.createElement('details')).textContent = 'no';
            else cacheFetchJSON(
                `${config.subpath}/-/api/data?runid=${this.source.notif.runid}`,
                { headers: { 'Authorization': `Basic ${passwordRequired()}` } })
                .then(({ data }) => data
                    .forEach(({ key, ts, data }) => {
                        const details = this.data.appendChild(document.createElement('details'));
                        try { data = JSON.stringify(JSON.parse(data), null, 4); } catch { }
                        details
                            .appendChild(document.createElement('summary'))
                            .textContent = `${new Date(ts * 1000).toLocaleString()}: ${key}`;
                        details
                            .appendChild(document.createElement('pre'))
                            .textContent = data;
                    }))
                .catch(err => {
                    passwordRequired._credentials = null;
                    alert(`${err} lol`);
                    this.data.removeAttribute('open');
                    setTimeout(_ => this.data.ontoggle = pontoggle, 1000);
                });
        }

        /** @param {NotifListItemCE} it */
        setSourceNotifItem(it) {
            this.id = `details--${it.notif.runid}`;

            this.source = it;
            this.style.setProperty('--runid', stableRandomColor(it.notif.runid));

            this.runid.textContent = it.notif.runid;
            for (const tag of it.notif.tags)
                this.tags.appendChild(document.createElement(TagPillCE.tag)).setTag(tag);

            // if *somehow* it was toggled before `setSourceNotifItem`
            if (this._fetch_right_away) this._fetchData();
            else this.data.ontoggle = this._fetchData.bind(this);
        }
    }

    customElements.define(NotifListCE.tag, NotifListCE);
    customElements.define(TagPillCE.tag, TagPillCE);
    customElements.define(TagComboBoxCE.tag, TagComboBoxCE);
    customElements.define(NotifListItemCE.tag, NotifListItemCE);
    customElements.define(NotifDetailsCE.tag, NotifDetailsCE);

    // XXX: slap-meta
    onkeydown = e => {
        if (e.ctrlKey && 'k' === e.key || '/' === e.key) {
            e.preventDefault();
            document.body.firstElementChild.shadowRoot.getElementById('tags-all').shadowRoot.getElementById('text').focus();
        }
    };

}); };
