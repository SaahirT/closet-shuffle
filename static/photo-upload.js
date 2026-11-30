const dropZone = document.querySelector("#photo-drop-zone");

if (dropZone) {
    const input = document.querySelector("#item-photo");
    const status = document.querySelector("#photo-status");

    input.addEventListener("change", () => {
        status.textContent = "";
    });

    dropZone.addEventListener("dragover", (event) => {
        if (!event.dataTransfer.types.includes("Files")) return;

        event.preventDefault();
        event.dataTransfer.dropEffect = "copy";
        dropZone.classList.add("is-dragging");
    });

    dropZone.addEventListener("dragleave", (event) => {
        if (!dropZone.contains(event.relatedTarget)) {
            dropZone.classList.remove("is-dragging");
        }
    });

    dropZone.addEventListener("drop", (event) => {
        event.preventDefault();
        dropZone.classList.remove("is-dragging");

        const files = event.dataTransfer.files;
        if (files.length !== 1) {
            status.textContent = "Drop one photo at a time.";
            return;
        }

        input.files = files;
        status.textContent = `Selected: ${files[0].name}`;
    });
}