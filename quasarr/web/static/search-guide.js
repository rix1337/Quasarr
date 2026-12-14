/* Each row is a real test case. Keep display names separate from the query sent to preview. */
function createSearchGuide(container, onEdit) {
  const rows = new Map();

  function render(categories, queries, choices) {
    rows.clear();
    container.replaceChildren();
    for (const {id, name} of categories) {
      const row = document.createElement('section');
      row.className = 'search-case';
      const title = document.createElement('label');
      title.htmlFor = 'query-' + id;
      title.append(uiMessage(name));
      const input = document.createElement('input');
      input.id = title.htmlFor;
      input.autocomplete = 'off';
      input.spellcheck = false;
      input.placeholder = 'Enter a title';
      const examples = choices[id] || [];
      const current = examples.find(item => item.query === queries[id]);
      input.value = current ? current.label : queries[id] || '';
      const status = document.createElement('div');
      status.className = 'search-outcome';
      status.setAttribute('role', 'status');
      row.append(title, input);
      if (examples.length) {
        const select = document.createElement('select');
        select.setAttribute('aria-label', name);
        const prompt = document.createElement('option');
        prompt.value = '';
        prompt.textContent = 'Choose another release';
        select.append(prompt);
        examples.forEach(({label}, index) => {
          const option = document.createElement('option');
          option.value = String(index);
          option.translate = false;
          option.textContent = label;
          select.append(option);
        });
        select.onchange = () => {
          const example = examples[select.value];
          if (!example) return;
          select.value = '';
          input.value = example.label;
          onEdit(id, example.query);
        };
        row.append(select);
      }
      input.oninput = () => onEdit(id, input.value.trim());
      input.onkeydown = event => {
        if (event.key === 'Enter') {
          event.preventDefault();
          document.getElementById('search-test').click();
        }
      };
      row.append(status);
      rows.set(id, status);
      container.append(row);
    }
  }

  function result(id, message, passed, detail) {
    const status = rows.get(id);
    if (!status) return;
    status.className = 'search-outcome ' + (passed ? 'verified' : 'unverified');
    status.replaceChildren(uiMessage(message));
    if (detail) {
      const text = document.createElement('span');
      text.translate = false;
      text.textContent = detail;
      status.append(text);
    }
  }

  function clear() {
    for (const status of rows.values()) {
      status.className = 'search-outcome';
      status.replaceChildren();
    }
  }
  return {render, result, clear};
}
