for (const button of document.querySelectorAll("[data-use-location]")) {
    const form = button.closest("form");
    const status = form.querySelector("[data-location-status]");

    if (!("geolocation" in navigator)) {
        button.hidden = true;
        continue;
    }

    button.addEventListener("click", () => {
        button.disabled = true;
        status.textContent = "Finding your location…";

        navigator.geolocation.getCurrentPosition(
            (position) => {
                form.elements.latitude.value = position.coords.latitude.toFixed(4);
                form.elements.longitude.value = position.coords.longitude.toFixed(4);
                form.submit();
            },
            (error) => {
                button.disabled = false;
                status.textContent = error.code === error.PERMISSION_DENIED
                    ? "Location access was blocked. Type your city instead."
                    : "Couldn't get your location. Type your city instead.";
            },
            { timeout: 10000, maximumAge: 600000 },
        );
    });
}
