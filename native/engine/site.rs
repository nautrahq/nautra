// SPDX-License-Identifier: Apache-2.0
//! class: A — the files of a site that `nautra web` writes: what a browser needs to run an image.
use std::path::Path;

static FILES: &[(&str, &[u8])] = &[
    ("index.html", include_bytes!("web/index.html")),
    // Hosts of static files answer a path they do not know with this one, and it starts the image.
    ("404.html", include_bytes!("web/index.html")),
    ("nautra-sw.js", include_bytes!("web/nautra-sw.js")),
    ("__nautra/style.css", include_bytes!("web/style.css")),
    ("__nautra/nautra.svg", include_bytes!("web/nautra.svg")),
    ("__nautra/main.mjs", include_bytes!("web/main.mjs")),
    ("__nautra/worker.mjs", include_bytes!("web/worker.mjs")),
    ("__nautra/words.mjs", include_bytes!("web/words.mjs")),
    ("__nautra/http.mjs", include_bytes!("web/http.mjs")),
    ("__nautra/layers.mjs", include_bytes!("web/layers.mjs")),
    ("__nautra/nautra.mjs", include_bytes!("web/nautra.mjs")),
    ("__nautra/sealed.mjs", include_bytes!("web/sealed.mjs")),
    ("__nautra/shelf.mjs", include_bytes!("web/shelf.mjs")),
];

pub(super) fn write(dir: &str, kernel: &[u8]) -> std::io::Result<()> {
    let dir = Path::new(dir);
    std::fs::create_dir_all(dir.join("__nautra"))?;
    for (name, data) in FILES {
        std::fs::write(dir.join(name), data)?;
    }
    std::fs::write(dir.join("__nautra/kernel.wasm"), kernel)
}
