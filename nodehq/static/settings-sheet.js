// NodeHQ v1.4 — Device Settings Sheet (edit names, icons, and groups without hand-editing devices.local.json)

const SETTINGS_API = "/api/settings/devices";
const FALLBACK_ICON_URL = "/static/devices/mini-pc.png";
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
  if (!iconKey) return match ? "Auto · " + match.label : "Auto";
  return match ? match.label : iconKey;
}

export function initSettingsSheet({ state, apiFetch, apiUrl, showDeckToast, onSaved }) {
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
  let expandedPickerKey = null;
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
      const customGroup = (data.groups && data.groups[dev.key]) || "";
      const isSecondary = customGroup.toLowerCase() === "secondary" || customGroup.toLowerCase() === "other" || !dev.primary;
      const customTag = customGroup && !["primary", "secondary", "other"].includes(customGroup.toLowerCase()) ? customGroup : "";
      return {
        key: dev.key,
        id: dev.id,
        hostname: dev.hostname || dev.key,
        defaultName: dev.alias ? (dev.hostname || dev.key) : (dev.name || dev.key),
        name: dev.name || dev.key,
        alias: dev.alias || "",
        icon: dev.icon || "",
        effectiveIcon: dev.effective_icon || "linux",
        defaultImage: dev.image || FALLBACK_ICON_URL,
        os: dev.os || "",
        status: dev.status || "unknown",
        isSelf: Boolean(dev.is_self),
        lanDevice: Boolean(dev.lan_device),
        isOverrideOnly: dev.status === "saved_override",
        tier: isSecondary && !dev.is_self ? "secondary" : "primary",
        groupTag: customTag,
        initialPrimary: Boolean(dev.primary),
      };
    });
  }

  function validateRow(row) {
    const errors = {};
    if (row.alias) {
      if (hasControlChars(row.alias)) errors.alias = "Display name cannot include control characters.";
      else if (row.alias.trim().length > MAX_ALIAS_LEN) errors.alias = `Max ${MAX_ALIAS_LEN} characters.`;
    }
    if (row.groupTag) {
      if (hasControlChars(row.groupTag)) errors.groupTag = "Group name cannot include control characters.";
      else if (row.groupTag.trim().length > MAX_GROUP_LEN) errors.groupTag = `Max ${MAX_GROUP_LEN} characters.`;
    }
    if (row.icon && !iconsCatalog.some((item) => item.key === row.icon)) {
      errors.icon = "Choose one of the shipped device icons.";
    }
    return errors;
  }

  function hasValidationErrors() {
    return draftRows.some((row) => Object.keys(validateRow(row)).length > 0);
  }

  function buildPayload() {
    const aliases = {};
    const icons = {};
    const primary = [];
    const groups = {};

    for (const row of draftRows) {
      const alias = row.alias.trim();
      const tag = row.groupTag.trim();
      if (alias) aliases[row.key] = alias;
      if (row.icon) icons[row.key] = row.icon;
      if (row.tier === "primary") {
        if (!row.isSelf) primary.push(row.key);
        if (tag) groups[row.key] = tag;
      } else if (!row.isSelf) {
        groups[row.key] = "Secondary";
      } else if (tag) {
        groups[row.key] = tag;
      }
    }
    return { aliases, icons, primary, groups };
  }

  function isDirty() {
    if (!serverData) return false;
    const baseline = cloneRowsFromServer(serverData);
    if (baseline.length !== draftRows.length) return true;
    return draftRows.some((row, i) => {
      const b = baseline[i];
      return row.key !== b.key || row.alias !== b.alias || row.icon !== b.icon ||
        row.tier !== b.tier || row.groupTag !== b.groupTag;
    });
  }

  function syncActionButtons() {
    const readOnly = isReadOnly();
    const invalid = hasValidationErrors();
    const dirty = isDirty();

    demoBanner.hidden = !readOnly;
    addBox.hidden = readOnly || loading || !serverData;
    addInput.disabled = readOnly || saving;
    addBtn.disabled = readOnly || saving;

    resetBtn.disabled = readOnly || saving || loading || !dirty;
    saveBtn.disabled = readOnly || saving || loading || !serverData || invalid;
    saveBtn.textContent = saving ? "Saving…" : "Save Changes";
  }

  function renderRows() {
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

      // Column 1: real device thumbnail + icon picker trigger
      const thumbCol = el("div", "stg-thumb-col");
      const thumbBtn = el("button", "stg-thumb-well");
      thumbBtn.type = "button";
      thumbBtn.disabled = readOnly || saving;
      thumbBtn.setAttribute("aria-label", "Choose icon for " + (row.alias || row.name));
      thumbBtn.setAttribute("aria-expanded", String(expandedPickerKey === row.key));
      const thumbImg = document.createElement("img");
      thumbImg.className = "stg-thumb-img";
      thumbImg.src = iconUrlFor(iconsCatalog, row.icon, row.defaultImage);
      thumbImg.alt = "";
      thumbBtn.append(thumbImg);

      const toggleIconBtn = el("button", "stg-icon-toggle", expandedPickerKey === row.key ? "Hide icons" : "Change icon");
      toggleIconBtn.type = "button";
      toggleIconBtn.disabled = readOnly || saving;
      const togglePicker = () => {
        expandedPickerKey = expandedPickerKey === row.key ? null : row.key;
        renderRows();
      };
      thumbBtn.addEventListener("click", togglePicker);
      toggleIconBtn.addEventListener("click", togglePicker);
      thumbCol.append(thumbBtn, toggleIconBtn);

      // Column 2: metadata + editable fields
      const fields = el("div", "stg-fields");
      const metaBar = el("div", "stg-meta-bar");
      const hostLine = el("div", "stg-host-line");
      const dot = el("span", "stg-dot" + (row.status === "online" ? " stg-dot-online" : ""));
      const hostSpan = el("span", "stg-host-key mono", row.key);
      const osText = row.os ? " · " + row.os : "";
      hostLine.append(dot, hostSpan, el("span", "", osText));
      metaBar.append(hostLine);

      const badges = el("div", "stg-host-line");
      if (row.isSelf) badges.append(el("span", "stg-badge", "This Host"));
      else if (row.lanDevice) badges.append(el("span", "stg-badge", "LAN Device"));
      else if (row.isOverrideOnly) {
        badges.append(el("span", "stg-badge", "Saved Override"));
        if (!readOnly) {
          const removeBtn = el("button", "stg-remove-btn", "Remove");
          removeBtn.type = "button";
          removeBtn.disabled = saving;
          removeBtn.addEventListener("click", () => {
            draftRows = draftRows.filter((item) => item.key !== row.key);
            if (expandedPickerKey === row.key) expandedPickerKey = null;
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
      nameInput.maxLength = MAX_ALIAS_LEN + 8;
      nameInput.disabled = readOnly || saving;
      nameInput.setAttribute("aria-label", "Display name for " + row.key);
      const nameErr = el("p", "stg-field-error", errors.alias || "");
      nameErr.hidden = !errors.alias;
      nameInput.addEventListener("input", () => {
        row.alias = nameInput.value;
        const rowErrs = validateRow(row);
        nameInput.classList.toggle("stg-input-invalid", Boolean(rowErrs.alias));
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
      primaryBtn.disabled = readOnly || saving;

      const secondaryBtn = el("button", "stg-seg-btn", "Secondary");
      secondaryBtn.type = "button";
      secondaryBtn.setAttribute("aria-pressed", String(row.tier === "secondary"));
      secondaryBtn.disabled = readOnly || saving || row.isSelf;
      if (row.isSelf) secondaryBtn.title = "This host stays in the Primary group";

      primaryBtn.addEventListener("click", () => {
        row.tier = "primary";
        primaryBtn.setAttribute("aria-pressed", "true");
        secondaryBtn.setAttribute("aria-pressed", "false");
        syncActionButtons();
      });
      secondaryBtn.addEventListener("click", () => {
        if (row.isSelf) return;
        row.tier = "secondary";
        row.groupTag = "";
        groupInput.value = "";
        primaryBtn.setAttribute("aria-pressed", "false");
        secondaryBtn.setAttribute("aria-pressed", "true");
        syncActionButtons();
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
      groupInput.maxLength = MAX_GROUP_LEN + 8;
      groupInput.disabled = readOnly || saving;
      groupInput.setAttribute("aria-label", "Custom group label for " + row.key);
      const groupErr = el("p", "stg-field-error", errors.groupTag || "");
      groupErr.hidden = !errors.groupTag;
      groupInput.addEventListener("input", () => {
        row.groupTag = groupInput.value;
        if (row.groupTag.trim() && row.tier === "secondary") {
          row.tier = "primary";
          primaryBtn.setAttribute("aria-pressed", "true");
          secondaryBtn.setAttribute("aria-pressed", "false");
        }
        const rowErrs = validateRow(row);
        groupInput.classList.toggle("stg-input-invalid", Boolean(rowErrs.groupTag));
        groupErr.textContent = rowErrs.groupTag || "";
        groupErr.hidden = !rowErrs.groupTag;
        card.classList.toggle("stg-row-invalid", Object.keys(rowErrs).length > 0);
        syncActionButtons();
      });
      groupField.append(groupInput, groupErr);

      grid.append(nameField, tierField, groupField);
      fields.append(metaBar, grid);
      main.append(thumbCol, fields);
      card.append(main);

      // Expandable visual hardware icon picker
      if (expandedPickerKey === row.key && !readOnly) {
        const picker = el("div", "stg-icon-picker");
        const pickerHead = el("div", "stg-icon-picker-head");
        pickerHead.append(
          el("span", "", "Select hardware icon · " + iconLabelFor(iconsCatalog, row.icon, row.effectiveIcon)),
        );
        const iconGrid = el("div", "stg-icon-grid");
        iconGrid.setAttribute("role", "radiogroup");
        iconGrid.setAttribute("aria-label", "Icon choices for " + row.key);

        // Auto option
        const autoBtn = el("button", "stg-icon-opt");
        autoBtn.type = "button";
        autoBtn.setAttribute("role", "radio");
        autoBtn.setAttribute("aria-checked", String(!row.icon));
        autoBtn.append(el("span", "stg-icon-auto-glyph", "Auto"), el("span", "", "Auto"));
        autoBtn.addEventListener("click", () => {
          row.icon = "";
          renderRows();
        });
        iconGrid.append(autoBtn);

        for (const item of iconsCatalog) {
          const opt = el("button", "stg-icon-opt");
          opt.type = "button";
          opt.setAttribute("role", "radio");
          opt.setAttribute("aria-checked", String(row.icon === item.key));
          const img = document.createElement("img");
          img.src = item.url;
          img.alt = "";
          opt.append(img, el("span", "", item.label));
          opt.addEventListener("click", () => {
            row.icon = item.key;
            renderRows();
          });
          iconGrid.append(opt);
        }

        picker.append(pickerHead, iconGrid);
        card.append(picker);
      }

      listEl.append(card);
    }

    syncActionButtons();
  }

  async function loadSettings() {
    loading = true;
    setError("");
    loadingEl.hidden = false;
    listEl.replaceChildren();
    syncActionButtons();
    try {
      const res = await apiFetch(apiUrl(SETTINGS_API));
      if (!res.ok) {
        const errBody = await res.json().catch(() => ({}));
        throw new Error(errBody.detail || "Could not load device settings.");
      }
      const data = await res.json();
      serverData = data;
      iconsCatalog = Array.isArray(data.available_icons) ? data.available_icons : [];
      draftRows = cloneRowsFromServer(data);
      expandedPickerKey = null;
      renderRows();
    } catch (err) {
      serverData = null;
      draftRows = [];
      setError(err?.message || "Could not load device settings.");
    } finally {
      loading = false;
      loadingEl.hidden = true;
      syncActionButtons();
    }
  }

  async function saveSettings() {
    if (isReadOnly() || saving || hasValidationErrors()) return;
    saving = true;
    setError("");
    syncActionButtons();
    try {
      const payload = buildPayload();
      const res = await apiFetch(apiUrl(SETTINGS_API), {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || "Could not save device settings.");
      }
      serverData = data;
      iconsCatalog = Array.isArray(data.available_icons) ? data.available_icons : iconsCatalog;
      draftRows = cloneRowsFromServer(data);
      expandedPickerKey = null;
      showDeckToast("Device settings saved");
      dialog.close();
      if (typeof onSaved === "function") await onSaved();
    } catch (err) {
      setError(err?.message || "Could not save device settings.");
    } finally {
      saving = false;
      syncActionButtons();
    }
  }

  function addCustomHostname() {
    if (isReadOnly() || saving) return;
    const raw = addInput.value.trim().toLowerCase();
    addError.hidden = true;
    addError.textContent = "";
    if (!isValidKey(raw)) {
      addError.textContent = "Enter a valid hostname (letters, digits, '.', '_' or '-').";
      addError.hidden = false;
      return;
    }
    if (draftRows.some((r) => r.key === raw)) {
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
      effectiveIcon: "linux",
      defaultImage: FALLBACK_ICON_URL,
      os: "Saved override",
      status: "saved_override",
      isSelf: false,
      lanDevice: false,
      isOverrideOnly: true,
      tier: "primary",
      groupTag: "",
      initialPrimary: true,
    });
    addInput.value = "";
    renderRows();
    const addedCard = listEl.querySelector(`[data-device-key="${CSS.escape(raw)}"] input`);
    addedCard?.focus();
  }

  function openSheet() {
    if (!dialog.open) dialog.showModal();
    body.scrollTop = 0;
    addInput.value = "";
    addError.hidden = true;
    loadSettings();
  }

  function closeSheet() {
    if (dialog.open) dialog.close();
  }

  openBtn.addEventListener("click", openSheet);
  closeBtn.addEventListener("click", closeSheet);
  cancelBtn.addEventListener("click", closeSheet);
  resetBtn.addEventListener("click", () => {
    if (!serverData || saving) return;
    draftRows = cloneRowsFromServer(serverData);
    expandedPickerKey = null;
    setError("");
    renderRows();
  });
  saveBtn.addEventListener("click", saveSettings);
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
  dialog.addEventListener("close", () => {
    expandedPickerKey = null;
    openBtn.focus({ preventScroll: true });
  });

  return { open: openSheet };
}
