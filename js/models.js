// Model selection: populate and keep the two dropdowns in sync.

export function populateModelDropdowns(data) {
    const dropdown = document.getElementById('modelDropdown');
    const chatDropdown = document.getElementById('chatModelDropdown');
    if (!dropdown || !chatDropdown) return;

    dropdown.innerHTML = '';
    chatDropdown.innerHTML = '';

    data.catalog.forEach(m => {
        const opt1 = document.createElement('option');
        const opt2 = document.createElement('option');
        opt1.value = opt2.value = m.id;
        opt1.innerText = m.name + (m.id === data.recommendation ? ' (Rec)' : '');
        opt2.innerText = m.name;
        if (m.id === data.recommendation) {
            opt1.selected = true;
            opt2.selected = true;
        }
        dropdown.appendChild(opt1);
        chatDropdown.appendChild(opt2);
    });

    // Use onchange (not addEventListener) so repeated scans don't stack handlers.
    dropdown.onchange = (e) => { chatDropdown.value = e.target.value; };
    chatDropdown.onchange = (e) => { dropdown.value = e.target.value; };
}

export function getSelectedModelId() {
    return document.getElementById('chatModelDropdown')?.value || '';
}
