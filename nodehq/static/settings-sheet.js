// NodeHQ v1.3 — Device Settings Sheet (edit names, icons, and groups without hand-editing devices.local.json)

const SETTINGS_API = "/api/settings/devices";
const FALLBACK_ICON_URL = "/static/devices/mini-pc.png";
const REQUEST_TIMEOUT_MS = 15000;
const reservedTier = (name) => ["primary", "secondary", "other"].includes(name.trim().toLowerCase());
const MAX_ALIAS_LEN = 64;
const MAX_GROUP_LEN = 32;
const KEY_RE = /^[a-z0-9](?:[a-z0-9._-]{0,126}[a-z0-9])?$/;

const byId = (id) => document.getElementById(id);

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function codePointLength(str) {
  let count = 0;
  for (const _ of str) count++;
  return count;
}

function hasControlChars(str) {
  for (let i = 0; i < str.length; i++) {
    const code = str.charCodeAt(i);
    if (code < 32 || code === 127) return true;
  }
  return false;
}

function isValidKey(raw) {
  const key = String(raw || "").trim().toLowerCase();
  return Boolean(key && key.length <= 128 && !key.includes("..") && KEY_RE.test(key));
}

function iconUrlFor(iconsCatalog, iconKey, fallbackUrl) {
  if (iconKey) {
    const match = iconsCatalog.find((item) => item.key === iconKey);
    if (match && match.url) return match.url;
  }
  return fallbackUrl || FALLBACK_ICON_URL;
}

function iconLabelFor(iconsCatalog, iconKey, effectiveKey) {
  const target = iconKey || effectiveKey;
  const match = iconsCatalog.find((item) => item.key === target);
  if (!iconKey) return "Auto · " + (match?.label || effectiveKey);
  return match ? match.label : iconKey;
}

export function initSettingsSheet({ state, dotClassFor, apiFetch, apiUrl, showDeckToast, onSaved }) {
  const openBtn = byId("settings-open-btn");
  const dialog = byId("settings-dialog");
  if (!openBtn || !dialog) return { open: () => {} };

  const closeBtn = byId("settings-close-btn");
  const body = byId("settings-body");
  const demoBanner = byId("settings-demo-banner");
  const errorBanner = byId("settings-error-banner");
  const listEl = byId("settings-device-list");
  const loadingEl = byId("settings-loading");
  const addBox = byId("settings-add-box");
  const addInput = byId("settings-add-key");
  const addBtn = byId("settings-add-btn");
  const addError = byId("settings-add-error");
  const resetBtn = byId("settings-reset-btn");
  const cancelBtn = byId("settings-cancel-btn");
  const saveBtn = byId("settings-save-btn");

  let serverData = null;
  let draftRows = [];
  let iconsCatalog = [];
  let closePicker = null;
  let generation = 0;
  let request = null;
  let saving = false;
  let loading = false;

  function isReadOnly() {
    return Boolean(state.demo || state.readOnly || serverData?.read_only);
  }

  function setError(message) {
    if (!message) {
      errorBanner.hidden = true;
      errorBanner.textContent = "";
      return;
    }
    errorBanner.textContent = message;
    errorBanner.hidden = false;
  }

  function cloneRowsFromServer(data) {
    return (data.devices || []).map((dev) => {
      const keys = dev.override_keys?.length ? dev.override_keys : [dev.key];
      const groupKey = keys.find(key => Object.prototype.hasOwnProperty.call(data.groups || {}, key));
      const group = groupKey && typeof data.groups[groupKey] === "string" ? data.groups[groupKey] : "";
      const groupTag = reservedTier(group) ? "" : group;
      const tier = dev.primary || dev.is_self ? "primary" : "secondary";
      const hasExplicitSecondary = ["secondary", "other"].includes(group.trim().toLowerCase());
      const hasExplicitPrimary = Boolean(groupTag) || keys.some(key => (data.primary || []).includes(key));
      const explicitTier = hasExplicitSecondary ? "secondary" : hasExplicitPrimary ? "primary" : "";
      return {
        key: dev.key,
        id: dev.id,
        hostname: dev.hostname || dev.key,
        defaultName: dev.alias ? (dev.hostname || dev.key) : (dev.name || dev.key),
        name: dev.name || dev.key,
        alias: dev.alias || "",
        icon: dev.icon || "",
        aliasReadOnly: Boolean(dev.alias_read_only),
        overridesDisabled: Boolean(dev.overrides_disabled),
        automaticIcon: dev.automatic_icon || "linux",
        automaticImage: dev.automatic_image || FALLBACK_ICON_URL,
        currentImage: dev.image,
        keys,
        initial: { alias: dev.alias || "", icon: dev.icon || "", tier, explicitTier, groupTag },
        os: dev.os || "",
        status: dev.status || "unknown",
        isSelf: Boolean(dev.is_self),
        lanDevice: Boolean(dev.lan_device),
        isOverrideOnly: dev.status === "saved_override",
        tier,
        selectedTier: tier,
        explicitTier,
        groupTag,
      };
    });
  }

  function validateRow(row) {
    const errors = {};
    if (row.alias && !row.aliasReadOnly && row.alias !== row.initial?.alias) {
      if (hasControlChars(row.alias)) errors.alias = "Display name cannot include control characters.";
      else if (codePointLength(row.alias.trim()) > MAX_ALIAS_LEN) errors.alias = `Max ${MAX_ALIAS_LEN} characters.`;
    }
    if (row.groupTag && row.groupTag !== row.initial?.groupTag) {
      if (reservedTier(row.groupTag)) errors.groupTag = "Use the Group buttons for a tier. Choose a different custom name.";
      else if (hasControlChars(row.groupTag)) errors.groupTag = "Group name cannot include control characters.";
      else if (codePointLength(row.groupTag.trim()) > MAX_GROUP_LEN) errors.groupTag = `Max ${MAX_GROUP_LEN} characters.`;
    }
    if (row.icon && row.icon !== row.initial?.icon && !iconsCatalog.some((item) => item.key === row.icon)) {
      errors.icon = "Choose one of the shipped device icons.";
    }
    return errors;
  }

  function hasValidationErrors() {
    return draftRows.some(row => Object.keys(validateRow(row)).length > 0 ||
      (!row.initial && !row.alias.trim() && !row.icon && !row.tier));
  }

  function buildPayload() {
    // Start with the exact stored sections. Discovery can infer hundreds of
    // tiers, and a single row can have overrides under several identifiers.
    const aliases = { __proto__: null, ...serverData.aliases };
    const icons = { __proto__: null, ...serverData.icons };
    const groups = { __proto__: null, ...serverData.groups };
    const primary = new Set(serverData.primary);
    const remaining = new Set(draftRows.filter(row => row.initial).map(row => row.key));
    for (const dev of serverData.devices) {
      if (remaining.has(dev.key)) continue;
      delete aliases[dev.key];
      delete icons[dev.key];
      delete groups[dev.key];
      primary.delete(dev.key);
    }
    for (const row of draftRows) {
      if (!row.aliasReadOnly && row.alias !== row.initial?.alias) {
        for (const key of row.keys) delete aliases[key];
        if (row.alias.trim()) aliases[row.key] = row.alias.trim();
      }
      if (row.icon !== row.initial?.icon) {
        for (const key of row.keys) delete icons[key];
        if (row.icon) icons[row.key] = row.icon;
      }
      const tierChanged = row.tier !== row.initial?.tier
        || row.explicitTier !== row.initial?.explicitTier
        || row.groupTag.trim() !== (row.initial?.groupTag || "");
      if (row.tier && tierChanged) {
        for (const key of row.keys) {
          primary.delete(key);
          delete groups[key];
        }
        if (row.tier === "secondary") groups[row.key] = "Secondary";
        else {
          if (!row.isSelf) primary.add(row.key);
          if (row.groupTag.trim()) groups[row.key] = row.groupTag.trim();
        }
      }
    }
    return { revision: serverData.revision, aliases, icons, primary: [...primary], groups };
  }

  function isDirty() {
    return serverData && (serverData.devices.length !== draftRows.length ||
      draftRows.some(row => !row.initial || Object.keys(row.initial).some(k => row[k] !== row.initial[k])));
  }

  function syncActionButtons() {
    const readOnly = isReadOnly();
    const invalid = hasValidationErrors();
    const dirty = isDirty();

    listEl.disabled = saving || readOnly || loading;
    closeBtn.disabled = cancelBtn.disabled = saving;
    demoBanner.hidden = !readOnly;
    addBox.hidden = readOnly || loading || !serverData;
    addInput.disabled = readOnly || saving;
    addBtn.disabled = readOnly || saving;

    resetBtn.disabled = readOnly || saving || loading || !dirty;
    saveBtn.disabled = readOnly || saving || loading || !dirty || invalid;
    saveBtn.textContent = saving ? "Saving…" : "Save Changes";
  }

  function renderRows() {
    closePicker = null;
    listEl.replaceChildren();
    const readOnly = isReadOnly();

    if (!draftRows.length) {
      listEl.append(el("div", "settings-empty", "No devices found yet. Add a device hostname below to pre-configure its name, icon, or group."));
      syncActionButtons();
      return;
    }

    for (const row of draftRows) {
      const errors = validateRow(row);
      const card = el("article", "stg-row" + (Object.keys(errors).length ? " stg-row-invalid" : ""));
      card.dataset.deviceKey = row.key;

      const main = el("div", "stg-row-main");

      const rowDisabled = readOnly || saving || Boolean(row.overridesDisabled);

      // Column 1: real device thumbnail + icon picker trigger
      const thumbCol = el("div", "stg-thumb-col");
      const thumbBtn = el("button", "stg-thumb-well");
      thumbBtn.type = "button";
      thumbBtn.disabled = rowDisabled;
      thumbBtn.setAttribute("aria-label", "Choose icon for " + (row.alias || row.name));
      thumbBtn.setAttribute("aria-expanded", "false");
      const thumbImg = document.createElement("img");
      thumbImg.className = "stg-thumb-img";
      thumbImg.src = iconUrlFor(iconsCatalog, row.icon, row.icon ? row.currentImage : row.automaticImage);
      thumbImg.alt = "";
      thumbBtn.append(thumbImg);

      const toggleIconBtn = el("button", "stg-icon-toggle", "Change icon");
      toggleIconBtn.type = "button";
      toggleIconBtn.disabled = rowDisabled;
      toggleIconBtn.setAttribute("aria-expanded", "false");
      const togglePicker = () => {
        const wasOpen = thumbBtn.getAttribute("aria-expanded") === "true";
        closePicker?.();
        if (wasOpen) return;
        const picker = el("div", "stg-icon-picker");
        const heading = el("div", "stg-icon-picker-head");
        const grid = el("div", "stg-icon-grid");
        grid.setAttribute("role", "radiogroup");
        grid.setAttribute("aria-label", "Icon choices for " + row.key);
        const refresh = () => {
          thumbImg.src = iconUrlFor(iconsCatalog, row.icon, row.icon ? row.currentImage : row.automaticImage);
          heading.textContent = "Hardware icon · " + iconLabelFor(iconsCatalog, row.icon, row.automaticIcon);
        };
        const choices = [{ key: "", label: "Auto", url: row.automaticImage }, ...iconsCatalog];
        if (row.initial?.icon && !iconsCatalog.some(item => item.key === row.initial.icon)) {
          choices.push({ key: row.initial.icon, label: "Custom", url: row.currentImage });
        }
        for (const item of choices) {
          const label = el("label", "stg-icon-opt");
          const radio = document.createElement("input");
          radio.type = "radio";
          radio.name = "icon-" + row.key;
          radio.value = item.key;
          radio.checked = row.icon === item.key;
          radio.addEventListener("change", () => {
            row.icon = radio.value;
            refresh();
            syncActionButtons();
          });
          const image = document.createElement("img");
          image.src = item.url;
          image.alt = "";
          label.append(radio, image, el("span", "", item.label));
          grid.append(label);
        }
        refresh();
        picker.append(heading, grid);
        card.append(picker);
        const setExpanded = (open) => {
          for (const button of [thumbBtn, toggleIconBtn]) button.setAttribute("aria-expanded", String(open));
          toggleIconBtn.textContent = open ? "Hide icons" : "Change icon";
        };
        setExpanded(true);
        closePicker = () => {
          picker.remove();
          setExpanded(false);
          closePicker = null;
        };
        grid.querySelector(":checked").focus();
      };
      thumbBtn.addEventListener("click", togglePicker);
      toggleIconBtn.addEventListener("click", togglePicker);
      thumbCol.append(thumbBtn, toggleIconBtn);

      // Column 2: metadata + editable fields
      const fields = el("div", "stg-fields");
      const metaBar = el("div", "stg-meta-bar");
      const hostLine = el("div", "stg-host-line");
      const dot = el("span", "stg-dot " + dotClassFor(row.status));
      const hostSpan = el("span", "stg-host-key mono", row.key);
      const osText = row.os ? " · " + row.os : "";
      hostLine.append(dot, hostSpan, el("span", "", osText));
      metaBar.append(hostLine);

      const badges = el("div", "stg-host-line");
      if (!row.initial) badges.append(el("span", "stg-label", "Enter a name or choose an icon or group."));
      if (row.isSelf) badges.append(el("span", "stg-badge", "This Host"));
      else if (row.lanDevice) badges.append(el("span", "stg-badge", "LAN Device"));
      else if (row.isOverrideOnly) {
        if (row.initial) badges.append(el("span", "stg-badge", "Saved Override"));
        if (!readOnly && !row.aliasReadOnly) {
          const removeBtn = el("button", "stg-remove-btn", "Remove");
          removeBtn.type = "button";
          removeBtn.disabled = saving;
          removeBtn.addEventListener("click", () => {
            draftRows = draftRows.filter((item) => item.key !== row.key);
            renderRows();
          });
          badges.append(removeBtn);
        }
      }
      metaBar.append(badges);

      const grid = el("div", "stg-controls-grid");

      // Display name field
      const nameField = el("label", "stg-field");
      nameField.append(el("span", "stg-label", "Display name"));
      const nameInput = document.createElement("input");
      nameInput.type = "text";
      nameInput.className = "stg-input" + (errors.alias ? " stg-input-invalid" : "");
      nameInput.value = row.alias;
      nameInput.placeholder = row.defaultName || row.key;
      nameInput.maxLength = (MAX_ALIAS_LEN + 8) * 2;
      nameInput.disabled = rowDisabled;
      nameInput.readOnly = Boolean(row.aliasReadOnly);
      if (row.aliasReadOnly) nameField.append(el("span", "stg-label", "Set by NODEHQ_ALIASES"));
      nameInput.setAttribute("aria-label", "Display name for " + row.key);
      if (errors.alias) nameInput.setAttribute("aria-invalid", "true");
      const nameErr = el("p", "stg-field-error", errors.alias || "");
      nameErr.hidden = !errors.alias;
      nameInput.addEventListener("input", () => {
        row.alias = nameInput.value;
        const rowErrs = validateRow(row);
        nameInput.classList.toggle("stg-input-invalid", Boolean(rowErrs.alias));
        nameInput.setAttribute("aria-invalid", String(Boolean(rowErrs.alias)));
        nameErr.textContent = rowErrs.alias || "";
        nameErr.hidden = !rowErrs.alias;
        card.classList.toggle("stg-row-invalid", Object.keys(rowErrs).length > 0);
        syncActionButtons();
      });
      nameField.append(nameInput, nameErr);

      // Group tier segmented control (Primary / Secondary)
      const tierField = el("div", "stg-field");
      tierField.append(el("span", "stg-label", "Group"));
      const segment = el("div", "stg-segment");
      segment.setAttribute("role", "group");
      segment.setAttribute("aria-label", "Group for " + row.key);

      const primaryBtn = el("button", "stg-seg-btn", "Primary");
      primaryBtn.type = "button";
      primaryBtn.setAttribute("aria-pressed", String(row.tier === "primary"));
      primaryBtn.disabled = rowDisabled;

      const secondaryBtn = el("button", "stg-seg-btn", "Secondary");
      secondaryBtn.type = "button";
      secondaryBtn.setAttribute("aria-pressed", String(row.tier === "secondary"));
      secondaryBtn.disabled = rowDisabled || row.isSelf;
      if (row.isSelf) secondaryBtn.title = "This host stays in the Primary group";

      primaryBtn.addEventListener("click", () => {
        row.selectedTier = "primary";
        if (!row.isSelf) row.explicitTier = "primary";
        updateGroup();
      });
      secondaryBtn.addEventListener("click", () => {
        if (row.isSelf) return;
        groupInput.value = row.groupTag = "";
        row.selectedTier = "secondary";
        row.explicitTier = "secondary";
        updateGroup();
      });
      segment.append(primaryBtn, secondaryBtn);
      tierField.append(segment);

      // Custom group label (optional)
      const groupField = el("label", "stg-field");
      groupField.append(el("span", "stg-label", "Custom group (optional)"));
      const groupInput = document.createElement("input");
      groupInput.type = "text";
      groupInput.className = "stg-input" + (errors.groupTag ? " stg-input-invalid" : "");
      groupInput.value = row.groupTag;
      groupInput.placeholder = "e.g. Studio, Lab";
      groupInput.maxLength = (MAX_GROUP_LEN + 8) * 2;
      groupInput.disabled = rowDisabled;
      groupInput.setAttribute("aria-label", "Custom group label for " + row.key);
      const groupErr = el("p", "stg-field-error", errors.groupTag || "");
      groupErr.hidden = !errors.groupTag;
      function updateGroup() {
        const tag = row.groupTag.trim();
        const tier = tag && !reservedTier(tag) ? "primary" : row.selectedTier;
        row.tier = tier;
        primaryBtn.setAttribute("aria-pressed", String(tier === "primary"));
        secondaryBtn.setAttribute("aria-pressed", String(tier === "secondary"));
        const rowErrs = validateRow(row);
        groupInput.classList.toggle("stg-input-invalid", Boolean(rowErrs.groupTag));
        groupInput.setAttribute("aria-invalid", String(Boolean(rowErrs.groupTag)));
        groupErr.textContent = rowErrs.groupTag || "";
        groupErr.hidden = !rowErrs.groupTag;
        card.classList.toggle("stg-row-invalid", Object.keys(rowErrs).length > 0);
        syncActionButtons();
      }
      groupInput.addEventListener("input", () => {
        row.groupTag = groupInput.value;
        updateGroup();
      });
      groupField.append(groupInput, groupErr);

      grid.append(nameField, tierField, groupField);
      fields.append(metaBar, grid);
      main.append(thumbCol, fields);
      card.append(main);

      listEl.append(card);
    }

    syncActionButtons();
  }

  function cancelRequest() {
    generation++;
    request?.abort();
    request = null;
    saving = loading = false;
  }

  async function sendRequest(save = false) {
    cancelRequest();
    const current = generation;
    const controller = new AbortController();
    request = controller;
    const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
    saving = save;
    loading = !save;
    setError("");
    loadingEl.hidden = save;
    if (!save) {
      serverData = closePicker = null;
      draftRows = [];
      listEl.replaceChildren();
    }
    syncActionButtons();
    try {
      const options = { signal: controller.signal };
      if (save) {
        options.method = "PUT";
        options.headers = { "Content-Type": "application/json" };
        options.body = JSON.stringify(buildPayload());
      }
      const res = await apiFetch(apiUrl(SETTINGS_API), options);
      const data = await res.json().catch(() => null);
      if (current !== generation || !dialog.open) return;
      controller.signal.throwIfAborted();
      if (!res.ok || !data) {
        throw new Error(typeof data?.detail === "string" ? data.detail : "Device settings request failed (HTTP " + res.status + ").");
      }
      if (save) {
        saving = false;
        syncActionButtons();
        showDeckToast("Device settings saved");
        dialog.close();
        await onSaved?.();
      } else {
        serverData = data;
        iconsCatalog = data.available_icons;
        draftRows = cloneRowsFromServer(data);
        renderRows();
      }
    } catch (err) {
      if (current !== generation || !dialog.open) return;
      setError(controller.signal.aborted
        ? "Request timed out. Reopen Device Settings to check the latest changes."
        : err.message || "Device settings request failed.");
      body.scrollTop = 0;
    } finally {
      clearTimeout(timeout);
      if (current === generation) {
        request = null;
        saving = loading = false;
        loadingEl.hidden = true;
        syncActionButtons();
      }
    }
  }

  function addCustomHostname() {
    if (isReadOnly() || saving || loading || !serverData) return;
    const raw = addInput.value.trim().replace(/\.$/, "").toLowerCase();
    addError.hidden = true;
    addError.textContent = "";
    if (!isValidKey(raw)) {
      addError.textContent = "Enter a valid hostname (letters, digits, '.', '_' or '-').";
      addError.hidden = false;
      return;
    }
    if (draftRows.some((r) => r.key === raw || r.keys.includes(raw))) {
      addError.textContent = "That device is already in the list.";
      addError.hidden = false;
      return;
    }
    draftRows.push({
      key: raw,
      id: raw,
      hostname: raw,
      defaultName: raw,
      name: raw,
      alias: "",
      icon: "",
      keys: [raw],
      automaticIcon: "linux",
      automaticImage: FALLBACK_ICON_URL,
      os: "Saved override",
      status: "saved_override",
      isSelf: false,
      lanDevice: false,
      isOverrideOnly: true,
      tier: "",
      selectedTier: "",
      explicitTier: "",
      groupTag: "",
    });
    addInput.value = "";
    renderRows();
    const addedCard = listEl.querySelector(`[data-device-key="${CSS.escape(raw)}"] input`);
    addedCard?.focus();
  }

  function openSheet() {
    if (dialog.open || saving) return;
    dialog.showModal();
    body.scrollTop = 0;
    addInput.value = "";
    addError.hidden = true;
    sendRequest();
  }

  function closeSheet() {
    if (saving) return;
    cancelRequest();
    if (dialog.open) dialog.close();
  }

  openBtn.addEventListener("click", openSheet);
  closeBtn.addEventListener("click", closeSheet);
  cancelBtn.addEventListener("click", closeSheet);
  resetBtn.addEventListener("click", () => {
    if (!serverData || saving) return;
    draftRows = cloneRowsFromServer(serverData);
    setError("");
    addInput.value = "";
    addError.hidden = true;
    renderRows();
  });
  saveBtn.addEventListener("click", () => {
    if (!isReadOnly() && !saving && !loading && isDirty() && !hasValidationErrors()) sendRequest(true);
  });
  addBtn.addEventListener("click", addCustomHostname);
  addInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      addCustomHostname();
    }
  });
  dialog.addEventListener("click", (e) => {
    if (e.target === dialog && !saving) closeSheet();
  });
  dialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    closeSheet();
  });
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    cancelRequest();
    closePicker = null;
    openBtn.focus({ preventScroll: true });
  });

  return { open: openSheet };
}
