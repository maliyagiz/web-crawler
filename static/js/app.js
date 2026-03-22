/* Shared utilities — kept minimal; page-specific logic lives in templates. */

document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('.url-cell').forEach(el => {
        el.title = el.textContent.trim();
    });
});
