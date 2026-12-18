/* Lụy AKB — Lightweight progressive enhancement (zero dependencies) */

(function () {
  "use strict";

  // 1. Global keyboard shortcut: press "/" to focus search input
  document.addEventListener("keydown", function (e) {
    if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey) return;
    const tag = (e.target && e.target.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select" || (e.target && e.target.isContentEditable)) {
      return;
    }
    const searchEl = document.querySelector("[data-global-search]");
    if (searchEl) {
      e.preventDefault();
      searchEl.focus();
      searchEl.select();
    }
  });

  // 2. Scan button loading indicator (form submits normally or via fetch)
  document.querySelectorAll("form[data-scan-form]").forEach(function (form) {
    form.addEventListener("submit", function () {
      const btn = form.querySelector("button[type='submit']");
      if (btn) {
        btn.disabled = true;
        btn.dataset.origText = btn.textContent;
        btn.textContent = "Đang quét thư mục…";
      }
    });
  });

  // 3. Video player error fallback + optional frame-to-poster capture
  function attachVideoHandlers(videoEl) {
    if (!videoEl || videoEl.dataset.bound === "1") return;
    videoEl.dataset.bound = "1";

    const mediaId = videoEl.dataset.mediaId;
    const fallbackEl = document.querySelector("[data-codec-fallback='" + mediaId + "']")
      || videoEl.parentElement.querySelector("[data-codec-fallback]");

    videoEl.addEventListener("error", function () {
      if (fallbackEl) {
        fallbackEl.classList.remove("hidden");
      }
    });

    // Capture a non-black video frame once playback progresses past fade-in
    if (videoEl.dataset.needsPoster === "1" && mediaId) {
      let captured = false;
      const tryCapture = function () {
        if (captured || videoEl.videoWidth === 0 || videoEl.videoHeight === 0) return;
        if (videoEl.currentTime < 0.8 && videoEl.duration > 2) return;
        try {
          const canvas = document.createElement("canvas");
          const scale = Math.min(1, 720 / Math.max(videoEl.videoWidth, videoEl.videoHeight));
          canvas.width = Math.max(160, Math.round(videoEl.videoWidth * scale));
          canvas.height = Math.max(90, Math.round(videoEl.videoHeight * scale));
          const ctx = canvas.getContext("2d");
          ctx.drawImage(videoEl, 0, 0, canvas.width, canvas.height);
          // Skip near-black fade-in frames
          const sample = ctx.getImageData(0, 0, Math.min(64, canvas.width), Math.min(36, canvas.height)).data;
          let lumSum = 0;
          for (let i = 0; i < sample.length; i += 4) {
            lumSum += 0.299 * sample[i] + 0.587 * sample[i + 1] + 0.114 * sample[i + 2];
          }
          const avgLum = lumSum / (sample.length / 4);
          if (avgLum < 16) return;
          captured = true;
          videoEl.removeEventListener("timeupdate", tryCapture);
          canvas.toBlob(function (blob) {
            if (!blob) return;
            const fd = new FormData();
            fd.append("file", blob, "poster.jpg");
            fetch("/api/media/" + mediaId + "/poster", { method: "POST", body: fd }).catch(function () {});
          }, "image/jpeg", 0.82);
        } catch (_err) {
          // Ignore canvas errors gracefully
        }
      };
      videoEl.addEventListener("timeupdate", tryCapture);
    }
  }

  document.querySelectorAll("video[data-player]").forEach(attachVideoHandlers);

  // Manual "Lưu khung hình hiện tại làm ảnh bìa" button
  document.querySelectorAll("[data-capture-poster]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      const mediaId = btn.dataset.capturePoster;
      const videoEl = document.querySelector("video[data-media-id='" + mediaId + "']");
      if (!videoEl || videoEl.videoWidth === 0) {
        alert("Hãy đợi video tải khung hình trước khi lưu ảnh bìa.");
        return;
      }
      const canvas = document.createElement("canvas");
      const scale = Math.min(1, 720 / Math.max(videoEl.videoWidth, videoEl.videoHeight));
      canvas.width = Math.round(videoEl.videoWidth * scale);
      canvas.height = Math.round(videoEl.videoHeight * scale);
      canvas.getContext("2d").drawImage(videoEl, 0, 0, canvas.width, canvas.height);
      canvas.toBlob(function (blob) {
        if (!blob) return;
        const fd = new FormData();
        fd.append("file", blob, "poster.jpg");
        btn.disabled = true;
        fetch("/api/media/" + mediaId + "/poster", { method: "POST", body: fd })
          .then(function (r) { return r.json(); })
          .then(function (data) {
            btn.disabled = false;
            if (data.ok) {
              btn.textContent = "Đã lưu ảnh bìa ✓";
            }
          })
          .catch(function () {
            btn.disabled = false;
          });
      }, "image/jpeg", 0.85);
    });
  });

  // Reveal original file in Windows Explorer (for VLC/PotPlayer fallback)
  document.addEventListener("click", function (e) {
    const btn = e.target.closest("[data-reveal-media]");
    if (!btn) return;
    const mediaId = btn.dataset.revealMedia;
    btn.disabled = true;
    fetch("/api/media/" + mediaId + "/reveal", { method: "POST" })
      .then(function (r) { return r.json(); })
      .then(function () {
        btn.disabled = false;
        btn.textContent = "Đã mở thư mục chứa tệp";
      })
      .catch(function () {
        btn.disabled = false;
      });
  });

  // 4. Multi-media Stage Switcher on Post Detail page (ordered clips & images)
  const stageRoot = document.querySelector("[data-media-stage]");
  if (stageRoot) {
    const panels = Array.from(stageRoot.querySelectorAll("[data-stage-panel]"));
    const tabs = Array.from(stageRoot.querySelectorAll("[data-stage-tab]"));
    const counterEl = stageRoot.querySelector("[data-stage-counter]");
    const prevBtn = stageRoot.querySelector("[data-stage-prev]");
    const nextBtn = stageRoot.querySelector("[data-stage-next]");
    let currentIdx = 0;

    function showIndex(idx) {
      if (panels.length === 0) return;
      currentIdx = (idx + panels.length) % panels.length;

      panels.forEach(function (panel, i) {
        const video = panel.querySelector("video");
        if (i === currentIdx) {
          panel.classList.remove("hidden");
          // Lazy-load video source only when activated
          if (video && !video.getAttribute("src") && video.dataset.src) {
            video.setAttribute("src", video.dataset.src);
            video.load();
          }
          if (video) attachVideoHandlers(video);
        } else {
          if (video && !video.paused) {
            video.pause();
          }
          panel.classList.add("hidden");
        }
      });

      tabs.forEach(function (tab, i) {
        const active = i === currentIdx;
        tab.classList.toggle("is-active", active);
        tab.setAttribute("aria-selected", active ? "true" : "false");
      });

      if (counterEl) {
        counterEl.textContent = (currentIdx + 1) + " / " + panels.length;
      }
    }

    tabs.forEach(function (tab, i) {
      tab.addEventListener("click", function () { showIndex(i); });
    });
    if (prevBtn) prevBtn.addEventListener("click", function () { showIndex(currentIdx - 1); });
    if (nextBtn) nextBtn.addEventListener("click", function () { showIndex(currentIdx + 1); });

    showIndex(0);
  }

  // 5. Post Editor: Media Picker, Reorder, Remove & Live Preview
  const editorForm = document.querySelector("[data-post-editor]");
  if (editorForm) {
    const attachedList = editorForm.querySelector("[data-attached-list]");
    const pickerInput = editorForm.querySelector("[data-picker-search]");
    const pickerResults = editorForm.querySelector("[data-picker-results]");
    const previewToggle = editorForm.querySelector("[data-toggle-preview]");
    const previewBox = editorForm.querySelector("[data-preview-box]");

    function renumberRows() {
      if (!attachedList) return;
      attachedList.querySelectorAll(".attached-row").forEach(function (row, idx) {
        const num = row.querySelector("[data-row-num]");
        if (num) num.textContent = "#" + (idx + 1);
      });
    }

    if (attachedList) {
      attachedList.addEventListener("click", function (e) {
        const row = e.target.closest(".attached-row");
        if (!row) return;
        if (e.target.closest("[data-move-up]")) {
          if (row.previousElementSibling) {
            attachedList.insertBefore(row, row.previousElementSibling);
            renumberRows();
          }
        } else if (e.target.closest("[data-move-down]")) {
          if (row.nextElementSibling) {
            attachedList.insertBefore(row.nextElementSibling, row);
            renumberRows();
          }
        } else if (e.target.closest("[data-remove-row]")) {
          row.remove();
          renumberRows();
        }
      });
    }

    function escapeHtml(str) {
      return String(str || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }

    function addAttachedMedia(item) {
      if (!attachedList) return;
      const div = document.createElement("div");
      div.className = "attached-row";
      div.innerHTML =
        '<input type="hidden" name="media_id" value="' + item.id + '">' +
        '<input type="hidden" name="media_source_txt" value="' + escapeHtml(item.paired_txt_rel_path || "") + '">' +
        '<div class="attached-row-head">' +
          '<div><strong data-row-num>#</strong> ' +
            '<span class="badge">' + (item.media_type === "image" ? "Ảnh" : "Video") + '</span> ' +
            '<strong>' + escapeHtml(item.display_title) + '</strong> ' +
            '<span class="field-hint">(' + escapeHtml(item.collection_label) + ')</span>' +
          '</div>' +
          '<div class="header-actions">' +
            '<button type="button" class="btn btn-sm" data-move-up aria-label="Lên">↑</button>' +
            '<button type="button" class="btn btn-sm" data-move-down aria-label="Xuống">↓</button>' +
            '<button type="button" class="btn btn-sm btn-danger" data-remove-row>Gỡ</button>' +
          '</div>' +
        '</div>' +
        '<div class="field">' +
          '<label>Chú thích / ghi chú đi kèm mục này trong bài (tùy chọn)</label>' +
          '<textarea class="textarea" name="media_caption" rows="2" placeholder="Nhập chú thích riêng hoặc giữ nội dung từ tệp TXT...">' +
            escapeHtml(item.txt_content || "") +
          '</textarea>' +
        '</div>';
      attachedList.appendChild(div);
      renumberRows();
    }

    let searchTimer = null;
    function runPickerSearch(q) {
      if (!pickerResults) return;
      fetch("/api/media/search?q=" + encodeURIComponent(q || "") + "&limit=20")
        .then(function (r) { return r.json(); })
        .then(function (data) {
          pickerResults.innerHTML = "";
          if (!data.items || data.items.length === 0) {
            pickerResults.innerHTML = '<div class="picker-item">Không tìm thấy media phù hợp.</div>';
            return;
          }
          data.items.forEach(function (item) {
            const row = document.createElement("div");
            row.className = "picker-item";
            row.innerHTML =
              '<div>' +
                '<span class="badge">' + (item.media_type === "image" ? "Ảnh" : "Clip") + '</span> ' +
                '<strong>' + escapeHtml(item.display_title) + '</strong>' +
                '<div class="field-hint">' + escapeHtml(item.rel_path) + ' · ' + escapeHtml(item.size_fmt) + '</div>' +
              '</div>' +
              '<button type="button" class="btn btn-sm btn-primary">+ Thêm vào bài</button>';
            row.querySelector("button").addEventListener("click", function () {
              addAttachedMedia(item);
            });
            pickerResults.appendChild(row);
          });
        })
        .catch(function () {});
    }

    if (pickerInput) {
      pickerInput.addEventListener("input", function () {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(function () {
          runPickerSearch(pickerInput.value);
        }, 200);
      });
      pickerInput.addEventListener("focus", function () {
        if (pickerResults && pickerResults.children.length === 0) {
          runPickerSearch(pickerInput.value);
        }
      });
    }

    if (previewToggle && previewBox) {
      previewToggle.addEventListener("click", function () {
        const isHidden = previewBox.classList.toggle("hidden");
        previewToggle.textContent = isHidden ? "Xem trước bài" : "Ẩn xem trước";
        if (!isHidden) {
          const title = editorForm.querySelector("[name='title']").value || "(Chưa có tiêu đề)";
          const summary = editorForm.querySelector("[name='summary']").value || "";
          const body = editorForm.querySelector("[name='body']").value || "";
          const saved = editorForm.querySelector("[name='saved_notes']").value || "";
          const savedLabel = editorForm.querySelector("[name='saved_notes_label']").value || "Ghi chú lưu từ tệp";
          const source = editorForm.querySelector("[name='source_credit']").value || "";
          const count = attachedList ? attachedList.querySelectorAll(".attached-row").length : 0;

          previewBox.innerHTML =
            '<div class="badge badge-accent">Xem trước · ' + count + ' media đính kèm</div>' +
            '<h2 class="article-title" style="font-size:1.55rem;margin-top:0.5rem">' + escapeHtml(title) + '</h2>' +
            (summary ? '<p style="color:var(--ink-soft)">' + escapeHtml(summary) + '</p>' : '') +
            (body ? '<div class="prose"><p>' + escapeHtml(body) + '</p></div>' : '') +
            (saved
              ? '<div class="saved-notes-card" style="margin-top:1rem"><div class="saved-notes-label">' +
                escapeHtml(savedLabel) + '</div><p class="saved-block-para" style="margin-top:0.6rem">' +
                escapeHtml(saved) + '</p></div>'
              : '') +
            (source ? '<p class="field-hint" style="margin-top:0.8rem">Nguồn: ' + escapeHtml(source) + '</p>' : '');
        }
      });
    }
  }
})();
