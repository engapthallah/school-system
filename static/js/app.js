/* School Management System - Core Frontend App Logic */

document.addEventListener('DOMContentLoaded', () => {
    // Configure HTMX to include Django CSRF token in all requests
    document.body.addEventListener('htmx:configRequest', (evt) => {
        const csrfToken = getCookie('csrftoken');
        if (csrfToken) {
            evt.detail.headers['X-CSRFToken'] = csrfToken;
        }
    });

    // Support HTMX toast trigger header 'HX-Trigger: showToast'
    document.body.addEventListener('showToast', (evt) => {
        const detail = evt.detail;
        if (window.Alpine && window.Alpine.store('toasts')) {
            window.Alpine.store('toasts').add(detail.message || 'Notification', detail.type || 'info');
        }
    });
});

// Helper function to extract cookie values by name
function getCookie(name) {
    let cookieValue = null;
    if (document.cookie && document.cookie !== '') {
        const cookies = document.cookie.split(';');
        for (let i = 0; i < cookies.length; i++) {
            const cookie = cookies[i].trim();
            if (cookie.substring(0, name.length + 1) === (name + '=')) {
                cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
                break;
            }
        }
    }
    return cookieValue;
}
