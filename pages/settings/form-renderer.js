function pathJoin(prefix, key) {
  return prefix ? `${prefix}.${key}` : key;
}

function normalizeOptions(options = {}) {
  const raw = options.collapsedObjectPaths;
  const rawExpanded = options.expandedObjectPaths;
  return {
    ...options,
    collapsedObjectPaths: raw instanceof Set ? raw : new Set(raw),
    expandedObjectPaths: rawExpanded instanceof Set ? rawExpanded : new Set(rawExpanded),
  };
}

function isDisabledPath(path, options = {}) {
  if (typeof options.isFieldDisabled !== "function") {
    return false;
  }
  return Boolean(options.isFieldDisabled(path));
}

function setByPath(target, path, value) {
  const parts = path.split(".");
  let cursor = target;

  parts.forEach((part, index) => {
    if (index === parts.length - 1) {
      cursor[part] = value;
      return;
    }
    if (!cursor[part] || typeof cursor[part] !== "object") {
      cursor[part] = {};
    }
    cursor = cursor[part];
  });
}

function buildCollapseShell(titleText, titleClassName = "section-title") {
  const wrapper = document.createElement("section");
  wrapper.className = "form-object is-collapsible";

  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "form-object-toggle";

  const copy = document.createElement("span");
  copy.className = "form-object-toggle-copy section-head";

  const title = document.createElement("span");
  title.className = titleClassName;
  title.textContent = titleText;
  copy.appendChild(title);

  const action = document.createElement("span");
  action.className = "form-object-toggle-action";

  const body = document.createElement("div");
  body.className = "form-object-body";

  toggle.append(copy, action);
  wrapper.append(toggle, body);
  return { wrapper, toggle, copy, action, body };
}

function bindCollapseToggle(shell, isCollapsed, onToggle) {
  const syncCollapsedState = () => {
    const collapsed = isCollapsed();
    shell.wrapper.classList.toggle("is-collapsed", collapsed);
    shell.toggle.setAttribute("aria-expanded", String(!collapsed));
    shell.action.textContent = collapsed ? "展开" : "收起";
  };
  shell.toggle.addEventListener("click", () => {
    onToggle();
    syncCollapsedState();
  });
  syncCollapsedState();
}

// 条目列表编辑器：用搜索 + 逐条增删替代长文本框，避免条目多时难以查找
function buildListEditor(items, disabled) {
  const wrapper = document.createElement("div");
  wrapper.className = "list-editor";

  const toolbar = document.createElement("div");
  toolbar.className = "list-editor-toolbar";

  const search = document.createElement("input");
  search.type = "search";
  search.className = "list-search";
  search.placeholder = "搜索条目";
  search.disabled = disabled;

  const count = document.createElement("span");
  count.className = "list-count";
  toolbar.append(search, count);

  const list = document.createElement("div");
  list.className = "list-items";

  const addRow = document.createElement("div");
  addRow.className = "list-add";

  const addInput = document.createElement("input");
  addInput.type = "text";
  addInput.className = "list-add-input";
  addInput.placeholder = "输入后回车添加，可粘贴多行批量导入";
  addInput.disabled = disabled;

  const addButton = document.createElement("button");
  addButton.type = "button";
  addButton.className = "ghost-button list-add-button";
  addButton.textContent = "添加";
  addButton.disabled = disabled;

  addRow.append(addInput, addButton);

  const valueNode = document.createElement("textarea");
  valueNode.className = "list-value";
  valueNode.hidden = true;

  const data = (Array.isArray(items) ? items : []).map((item) => String(item));

  const syncValue = () => {
    // 换行分隔，沿用 collectFormData 对 list 类型的解析方式
    valueNode.value = data.join("\n");
  };

  const visibleEntries = () => {
    const keyword = search.value.trim().toLowerCase();
    return data
      .map((text, index) => ({ text, index }))
      .filter(({ text }) => !keyword || text.toLowerCase().includes(keyword));
  };

  const renderCount = () => {
    count.textContent = search.value.trim()
      ? `${visibleEntries().length}/${data.length} 条`
      : `${data.length} 条`;
  };

  const renderRows = () => {
    list.innerHTML = "";
    if (!data.length) {
      const empty = document.createElement("div");
      empty.className = "list-empty";
      empty.textContent = "暂无条目";
      list.appendChild(empty);
      renderCount();
      return;
    }
    const entries = visibleEntries();
    if (!entries.length) {
      const empty = document.createElement("div");
      empty.className = "list-empty";
      empty.textContent = "没有匹配的条目";
      list.appendChild(empty);
      renderCount();
      return;
    }
    entries.forEach(({ text, index }) => {
      const row = document.createElement("div");
      row.className = "list-row";

      const input = document.createElement("input");
      input.type = "text";
      input.className = "list-row-input";
      input.value = text;
      input.disabled = disabled;
      input.addEventListener("input", () => {
        data[index] = input.value;
        syncValue();
      });
      input.addEventListener("blur", () => {
        // 清空后失焦视为删除，避免残留空行
        if (!input.value.trim()) {
          data.splice(index, 1);
          syncValue();
          renderRows();
        }
      });

      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "list-row-remove";
      remove.title = "删除该条目";
      remove.textContent = "×";
      remove.disabled = disabled;
      remove.addEventListener("click", () => {
        data.splice(index, 1);
        syncValue();
        renderRows();
      });

      row.append(input, remove);
      list.appendChild(row);
    });
    renderCount();
  };

  const addItems = () => {
    const incoming = addInput.value
      .split(/[\n\r]+/)
      .map((item) => item.trim())
      .filter(Boolean);
    if (!incoming.length) {
      return;
    }
    incoming.forEach((item) => {
      if (!data.includes(item)) {
        data.push(item);
      }
    });
    addInput.value = "";
    syncValue();
    renderRows();
  };

  search.addEventListener("input", renderRows);
  addButton.addEventListener("click", addItems);
  addInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      addItems();
    }
  });
  addInput.addEventListener("paste", (event) => {
    const text = event.clipboardData?.getData("text") || "";
    // 粘贴多行内容时直接批量导入（与旧文本框“每行一个条目”保持一致）
    if (/[\n\r]/.test(text)) {
      event.preventDefault();
      addInput.value = text;
      addItems();
    }
  });

  syncValue();
  renderRows();
  wrapper.append(toolbar, list, addRow, valueNode);
  return { wrapper, valueNode };
}

function buildField(path, key, schema, value, options = {}) {
  const type = schema.type || "string";
  const disabled = isDisabledPath(path, options);

  if (type === "object") {
    const isCollapsible =
      options.collapsedObjectPaths.has(path) || options.expandedObjectPaths.has(path);
    if (isCollapsible) {
      // 对象即独立设置组：标题使用组级高亮样式
      const shell = buildCollapseShell(schema.description || key, "section-title section-group-title");
      if (schema.hint) {
        const hint = document.createElement("span");
        hint.className = "section-hint";
        hint.textContent = schema.hint;
        shell.copy.appendChild(hint);
      }
      shell.toggle.disabled = disabled;
      if (!objectCollapsedState.has(path)) {
        objectCollapsedState.set(path, !options.expandedObjectPaths.has(path));
      }
      let collapsed = objectCollapsedState.get(path);
      bindCollapseToggle(shell, () => collapsed, () => {
        collapsed = !collapsed;
        objectCollapsedState.set(path, collapsed);
      });
      shell.body.appendChild(buildChildGrid(schema, value, path, options));
      if (disabled) {
        shell.wrapper.classList.add("is-disabled");
      }
      return shell.wrapper;
    }

    const wrapper = document.createElement("section");
    wrapper.className = "form-object";
    if (disabled) {
      wrapper.classList.add("is-disabled");
    }
    const header = document.createElement("div");
    header.className = "section-head";

    const title = document.createElement("div");
    title.className = "section-title";
    title.textContent = schema.description || key;
    header.appendChild(title);

    if (schema.hint) {
      const hint = document.createElement("div");
      hint.className = "section-hint";
      hint.textContent = schema.hint;
      header.appendChild(hint);
    }

    wrapper.appendChild(header);
    wrapper.appendChild(buildChildGrid(schema, value, path, options));
    return wrapper;
  }

  // 复选框组与条目列表都含多个可点击控件，外层必须用 div：
  // label 嵌套 label / 多个控件是非法或歧义结构，点击空白/文字会误触发第一个控件
  // 传了 options 数组（即使为空）也按复选框组渲染，空选项由调用方注明“暂无可选”
  const useDivWrapper = type === "list";
  const field = document.createElement(useDivWrapper ? "div" : "label");
  field.className = "field";
  if (type === "bool") {
    field.classList.add("checkbox-field");
  }
  if (disabled) {
    field.classList.add("is-disabled");
  }

  const copy = document.createElement("div");
  copy.className = "field-copy";

  const label = document.createElement("div");
  label.className = "field-label";
  label.textContent = schema.description || key;
  copy.appendChild(label);

  if (schema.hint) {
    const hint = document.createElement("div");
    hint.className = "field-hint";
    hint.textContent = schema.hint;
    copy.appendChild(hint);
  }

  field.appendChild(copy);

  const control = document.createElement("div");
  control.className = "field-control";

  let input;
  if (type === "bool") {
    const shell = document.createElement("span");
    shell.className = "switch";
    input = document.createElement("input");
    input.type = "checkbox";
    input.checked = Boolean(value);
    const slider = document.createElement("span");
    slider.className = "slider";
    shell.appendChild(input);
    shell.appendChild(slider);
    control.appendChild(shell);
  } else if ((type === "string" || type === "text") && schema.options?.length) {
    // 仅字符串类型支持单选下拉；list+options 走下面的复选框组
    input = document.createElement("select");
    schema.options.forEach((option) => {
      const node = document.createElement("option");
      node.value = option;
      node.textContent = option;
      if (String(value ?? schema.default ?? "") === option) {
        node.selected = true;
      }
      input.appendChild(node);
    });
    control.appendChild(input);
  } else if (type === "int") {
    input = document.createElement("input");
    input.type = "number";
    input.value = String(value ?? schema.default ?? 0);
    if (schema.slider) {
      if (schema.slider.min !== undefined) input.min = schema.slider.min;
      if (schema.slider.max !== undefined) input.max = schema.slider.max;
      if (schema.slider.step !== undefined) input.step = schema.slider.step;
    }
    control.appendChild(input);
  } else if (type === "list") {
    if (Array.isArray(schema.options)) {
      // 带固定选项的列表渲染为复选框组；展示文本优先取 options 对象自带的 label，
      // 其次取与 options 等长的 labels 数组（AstrBot 官方机制），最后回退为值本身
      const selected = new Set(
        (Array.isArray(value) ? value : []).map((item) => String(item))
      );
      const labels = Array.isArray(schema.labels) ? schema.labels : [];
      const group = document.createElement("div");
      group.className = "check-group";
      schema.options.forEach((option, optionIndex) => {
        const optionValue = String(option?.value ?? option);
        const optionLabel = option?.label ?? option?.description ?? labels[optionIndex] ?? optionValue;
        const label = document.createElement("label");
        label.className = "check-item";
        const box = document.createElement("input");
        box.type = "checkbox";
        box.value = optionValue;
        box.checked = selected.has(optionValue);
        box.dataset.path = path;
        box.dataset.type = "multiselect";
        box.disabled = disabled;
        label.append(box, document.createTextNode(optionLabel));
        group.appendChild(label);
      });
      if (!schema.options.length) {
        const empty = document.createElement("div");
        empty.className = "field-hint";
        empty.textContent = "暂无可选群聊";
        group.appendChild(empty);
      }
      control.appendChild(group);
      input = null;
    } else {
      const editor = buildListEditor(value, disabled);
      control.appendChild(editor.wrapper);
      input = editor.valueNode;
    }
  } else {
    const multiline =
      type === "text" ||
      String(value || "").includes("\n") ||
      key.includes("welcome");
    input = document.createElement(multiline ? "textarea" : "input");
    if (!multiline) {
      input.type = "text";
    }
    input.value = String(value ?? schema.default ?? "");
    control.appendChild(input);
  }

  if (input) {
    input.dataset.path = path;
    input.dataset.type = type;
    input.disabled = disabled;
  }
  field.appendChild(control);
  return field;
}

// 分组折叠状态（页面内保持，切换群不丢失）
const collapsedSections = new Set();

// 对象字段折叠状态（页面内保持，重渲染/切换群不丢失；首次取传入的 collapsed/expanded 默认值）
const objectCollapsedState = new Map();

function buildFieldsGrid(entries, values, normalizedOptions) {
  const grid = document.createElement("div");
  grid.className = "field-grid";
  if (normalizedOptions.singleColumn) {
    grid.classList.add("single-column");
  }
  entries.forEach(({ path, key, schema: fieldSchema }) => {
    grid.appendChild(
      buildField(
        path,
        key,
        fieldSchema,
        values?.[key] ?? fieldSchema.default,
        normalizedOptions
      )
    );
  });
  return grid;
}

function buildChildGrid(schema, value, path, options) {
  return buildFieldsGrid(
    Object.entries(schema.items || {}).map(([childKey, childSchema]) => ({
      path: pathJoin(path, childKey),
      key: childKey,
      schema: childSchema,
    })),
    value,
    options
  );
}

function buildCollapsibleSection(section, entries, values, normalizedOptions) {
  const shell = buildCollapseShell(section, "section-title section-group-title");
  const hintText = normalizedOptions.groups?.[section]?.hint;
  if (hintText) {
    const hint = document.createElement("span");
    hint.className = "section-hint";
    hint.textContent = hintText;
    shell.copy.appendChild(hint);
  }
  let collapsed = collapsedSections.has(section);
  bindCollapseToggle(shell, () => collapsed, () => {
    collapsed = !collapsed;
    if (collapsed) {
      collapsedSections.add(section);
    } else {
      collapsedSections.delete(section);
    }
  });
  shell.body.appendChild(buildFieldsGrid(entries, values, normalizedOptions));
  return shell.wrapper;
}

export function renderSchemaFields(root, schema, values, options = {}) {
  const normalizedOptions = normalizeOptions(options);
  root.innerHTML = "";

  const fragment = document.createDocumentFragment();
  const leadingKeys = new Set(normalizedOptions.leadingPaths || []);
  const groupTable = normalizedOptions.groups || {};

  // 置顶字段（如跟随开关）最先渲染
  const leadingEntries = [];
  // 按分组表归组（表内顺序即展示顺序）；表外字段沉底直接渲染
  const memberOf = {};
  Object.keys(groupTable).forEach((name) => {
    ((groupTable[name] || {}).items || []).forEach((key) => {
      if (!(key in memberOf)) {
        memberOf[key] = name;
      }
    });
  });
  const groups = new Map();
  const leftovers = [];
  Object.entries(schema).forEach(([key, fieldSchema]) => {
    if (leadingKeys.has(key)) {
      leadingEntries.push([key, fieldSchema]);
      return;
    }
    const section = memberOf[key];
    if (!section) {
      leftovers.push([key, fieldSchema]);
      return;
    }
    if (!groups.has(section)) {
      groups.set(section, []);
    }
    groups.get(section).push([key, fieldSchema]);
  });

  const toEntries = (list) =>
    list.map(([key, fieldSchema]) => ({ path: key, key, schema: fieldSchema }));

  if (leadingEntries.length) {
    fragment.appendChild(buildFieldsGrid(toEntries(leadingEntries), values, normalizedOptions));
  }
  Object.keys(groupTable).forEach((section) => {
    const entries = groups.get(section);
    if (!entries || !entries.length) {
      return;
    }
    // 单对象成组：直接渲染对象，标题改用组名（用对象自带的 hint，避免重复）
    if (entries.length === 1 && entries[0][1]?.type === "object") {
      const [key, fieldSchema] = entries[0];
      fragment.appendChild(
        buildField(
          key,
          key,
          { ...fieldSchema, description: section },
          values?.[key] ?? fieldSchema.default,
          normalizedOptions
        )
      );
      return;
    }
    fragment.appendChild(
      buildCollapsibleSection(section, toEntries(entries), values, normalizedOptions)
    );
  });
  if (leftovers.length) {
    fragment.appendChild(buildFieldsGrid(toEntries(leftovers), values, normalizedOptions));
  }

  root.appendChild(fragment);
}

function getByPath(target, path) {
  const parts = path.split(".");
  let cursor = target;
  for (const part of parts) {
    if (!cursor || typeof cursor !== "object") {
      return undefined;
    }
    cursor = cursor[part];
  }
  return cursor;
}

export function collectFormData(root) {
  const payload = {};
  // 收集所有字段（含禁用字段），使 payload 与页面展示的配置完全一致（所见即所得），
  // 不依赖后端根据 missing 字段回填来还原配置，从而与禁用态解耦。
  root.querySelectorAll("[data-path]").forEach((node) => {
    const { path, type } = node.dataset;
    let value;

    if (type === "bool") {
      value = node.checked;
    } else if (type === "int") {
      const parsed = Number(node.value);
      value = Number.isNaN(parsed) ? 0 : parsed;
    } else if (type === "list") {
      value = node.value
        .split(/\n+/)
        .map((item) => item.trim())
        .filter(Boolean);
    } else if (type === "multiselect") {
      // 同 path 的复选框累积为数组；先建空数组，保证全不选时也能提交 []
      let arr = getByPath(payload, path);
      if (!Array.isArray(arr)) {
        arr = [];
        setByPath(payload, path, arr);
      }
      if (node.checked) {
        arr.push(node.value);
      }
      return; // forEach 回调内用 return 跳过，不能用 continue
    } else {
      value = node.value;
    }

    setByPath(payload, path, value);
  });
  return payload;
}
