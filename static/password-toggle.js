for (const toggle of document.querySelectorAll("[data-password-toggle]")) {
    const input = document.getElementById(toggle.dataset.passwordToggle);
    if (!input) continue;

    toggle.addEventListener("click", () => {
        const showing = input.type === "text";
        input.type = showing ? "password" : "text";
        toggle.textContent = showing ? "Show" : "Hide";
        toggle.setAttribute("aria-pressed", String(!showing));
        input.focus();
    });

    // Always send the form with the password hidden again, so the browser
    // doesn't offer to save it as plain text.
    input.form?.addEventListener("submit", () => {
        input.type = "password";
    });
}
