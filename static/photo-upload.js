const dropZone = document.querySelector("#photo-drop-zone");

if (dropZone) {
    const input = document.querySelector("#item-photo");
    const status = document.querySelector("#photo-status");
    const preview = document.querySelector("#photo-preview");
    let previewUrl = null;

    const showPreview = () => {
        if (previewUrl) URL.revokeObjectURL(previewUrl);
        const file = input.files[0];
        if (!file || !file.type.startsWith("image/")) {
            previewUrl = null;
            preview.hidden = true;
            preview.removeAttribute("src");
            return;
        }
        previewUrl = URL.createObjectURL(file);
        preview.src = previewUrl;
        preview.hidden = false;
    };

    input.addEventListener("change", () => {
        status.textContent = "";
        showPreview();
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
        showPreview();
    });
}