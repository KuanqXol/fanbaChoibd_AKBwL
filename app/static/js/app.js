/* Lụy AKB — Lightweight progressive enhancement (GĐ 2A, zero dependencies) */

(function () {
  "use strict";

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // 1. Global keyboard shortcut: press "/" to focus search input
  document.addEventListener("keydown", function (e) {
    if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey) return;
    const tag = ((e.target && e.target.tagName) || "").toLowerCase();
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

  // 2. Scan button loading indicator + instant filter auto-submit
  document.querySelectorAll("form[data-scan-form]").forEach(function (form) {
    form.addEventListener("submit", function () {
      const btn = form.querySelector("button[type='submit']");
      if (btn) {
        btn.disabled = true;
        btn.textContent = "Đang quét thư mục…";
      }
    });
  });

  document.querySelectorAll("form[data-auto-filter-form] [data-auto-submit]").forEach(function (el) {
    el.addEventListener("change", function () {
      if (el.form) el.form.submit();
    });
  });

  // Helper: evaluate frame brightness + contrast (reject black transitions / blank frames)
  function scoreCanvasFrame(canvas) {
    const sw = Math.min(80, canvas.width);
    const sh = Math.min(45, canvas.height);
    const probe = document.createElement("canvas");
    probe.width = sw;
    probe.height = sh;
    const pctx = probe.getContext("2d");
    pctx.drawImage(canvas, 0, 0, sw, sh);
    const data = pctx.getImageData(0, 0, sw, sh).data;
    const count = data.length / 4;
    let sum = 0;
    let sumSq = 0;
    for (let i = 0; i < data.length; i += 4) {
      const lum = 0.299 * data[i] + 0.587 * data[i + 1] + 0.114 * data[i + 2];
      sum += lum;
      sumSq += lum * lum;
    }
    const mean = sum / count;
    const variance = Math.max(0, sumSq / count - mean * mean);
    const stddev = Math.sqrt(variance);
    return { mean: mean, stddev: stddev };
  }

  function renderVideoToCanvas(videoEl, maxDim) {
    const vw = videoEl.videoWidth;
    const vh = videoEl.videoHeight;
    if (!vw || !vh) return null;
    const scale = Math.min(1, (maxDim || 960) / Math.max(vw, vh));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(160, Math.round(vw * scale));
    canvas.height = Math.max(90, Math.round(vh * scale));
    canvas.getContext("2d").drawImage(videoEl, 0, 0, canvas.width, canvas.height);
    return canvas;
  }

  function uploadPosterBlob(mediaId, blob, source, focus) {
    const fd = new FormData();
    fd.append("file", blob, "poster.jpg");
    fd.append("source", source || "manual");
    if (focus) fd.append("focus", focus);
    return fetch("/api/media/" + mediaId + "/poster", { method: "POST", body: fd }).then(function (r) {
      return r.json();
    });
  }

  // 3. Video player error fallback + safe auto-poster capture (ONLY for clips without existing poster)
  function attachVideoHandlers(videoEl) {
    if (!videoEl || videoEl.dataset.bound === "1") return;
    videoEl.dataset.bound = "1";

    const mediaId = videoEl.dataset.mediaId;
    const fallbackEl =
      document.querySelector("[data-codec-fallback='" + mediaId + "']") ||
      (videoEl.parentElement && videoEl.parentElement.querySelector("[data-codec-fallback]"));

    videoEl.addEventListener("error", function () {
      if (fallbackEl) fallbackEl.classList.remove("hidden");
    });

    // Only auto-capture while user actually plays a clip that has NO poster yet
    if (videoEl.dataset.needsPoster === "1" && mediaId) {
      let captured = false;
      const tryAutoCapture = function () {
        if (captured || videoEl.videoWidth === 0 || videoEl.videoHeight === 0) return;
        if (videoEl.currentTime < 1.2 && videoEl.duration > 3) return;
        try {
          const canvas = renderVideoToCanvas(videoEl, 960);
          if (!canvas) return;
          const stats = scoreCanvasFrame(canvas);
          // Skip dark fade-ins or flat single-color title cards
          if (stats.mean < 22 || stats.stddev < 14) return;
          captured = true;
          videoEl.removeEventListener("timeupdate", tryAutoCapture);
          const focus = videoEl.videoHeight > videoEl.videoWidth ? "50% 20%" : "50% 35%";
          canvas.toBlob(
            function (blob) {
              if (!blob) return;
              uploadPosterBlob(mediaId, blob, "auto", focus)
                .then(function (data) {
                  if (data && data.ok && !data.skipped && data.poster_url) {
                    videoEl.setAttribute("poster", data.poster_url);
                    videoEl.dataset.needsPoster = "0";
                  }
                })
                .catch(function () {});
            },
            "image/jpeg",
            0.85
          );
        } catch (_err) {
          // Ignore gracefully
        }
      };
      videoEl.addEventListener("timeupdate", tryAutoCapture);
    }
  }

  document.querySelectorAll("video[data-player]").forEach(attachVideoHandlers);

  // Manual "Đặt khung hình làm ảnh bìa" button (ALWAYS takes precedence over auto/legacy)
  document.querySelectorAll("[data-capture-poster]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      const mediaId = btn.dataset.capturePoster;
      const videoEl = document.querySelector("video[data-media-id='" + mediaId + "']");
      if (!videoEl || videoEl.videoWidth === 0) {
        alert("Hãy đợi video tải xong khung hình (hoặc bấm phát/tua đến đoạn muốn chọn) trước khi đặt ảnh bìa.");
        return;
      }
      const focusSelect = document.querySelector("[data-poster-focus-select='" + mediaId + "']");
      const focus = focusSelect ? focusSelect.value : "";
      const canvas = renderVideoToCanvas(videoEl, 960);
      if (!canvas) return;

      btn.disabled = true;
      const origLabel = btn.textContent;
      btn.textContent = "Đang lưu ảnh bìa…";

      canvas.toBlob(
        function (blob) {
          if (!blob) {
            btn.disabled = false;
            btn.textContent = origLabel;
            return;
          }
          uploadPosterBlob(mediaId, blob, "manual", focus)
            .then(function (data) {
              btn.disabled = false;
              if (data && data.ok && data.poster_url) {
                btn.textContent = "Đã cập nhật ảnh bìa ✓";
                videoEl.setAttribute("poster", data.poster_url);
                videoEl.dataset.needsPoster = "0";

                const previewImg = document.querySelector("[data-poster-preview-img='" + mediaId + "']");
                const previewEmpty = document.querySelector("[data-poster-preview-empty='" + mediaId + "']");
                const srcLabel = document.querySelector("[data-poster-source-label='" + mediaId + "']");
                if (previewImg) {
                  previewImg.src = data.poster_url;
                  previewImg.style.setProperty("--poster-focus", data.poster_focus || "50% 25%");
                  previewImg.classList.remove("hidden");
                }
                if (previewEmpty) previewEmpty.classList.add("hidden");
                if (srcLabel) srcLabel.textContent = "(chọn thủ công)";
                setTimeout(function () {
                  btn.textContent = origLabel;
                }, 2200);
              } else {
                btn.textContent = origLabel;
              }
            })
            .catch(function () {
              btn.disabled = false;
              btn.textContent = origLabel;
            });
        },
        "image/jpeg",
        0.88
      );
    });
  });

  // 4. User-triggered Small-Batch Poster Generator (zero FFmpeg, deduplicated seeked, fault-tolerant)
  function captureBestFrameForUrl(fileUrl) {
    return new Promise(function (resolve) {
      const v = document.createElement("video");
      v.muted = true;
      v.playsInline = true;
      v.preload = "auto";
      v.crossOrigin = "anonymous";

      let settled = false;
      let seekTimer = null;
      let best = null;
      let sawDarkOnly = false;
      let gotMetadata = false;

      function finish(result) {
        if (settled) return;
        settled = true;
        clearTimeout(overallTimer);
        clearTimeout(seekTimer);
        v.pause();
        v.removeAttribute("src");
        v.load();
        resolve(result);
      }

      function finishWithBestOrError(errCode) {
        if (best && best.canvas) {
          best.canvas.toBlob(
            function (blob) {
              if (blob) finish({ ok: true, blob: blob, focus: best.focus });
              else finish({ ok: false, errorCode: "save_error" });
            },
            "image/jpeg",
            0.86
          );
        } else {
          finish({ ok: false, errorCode: errCode });
        }
      }

      const overallTimer = setTimeout(function () {
        finishWithBestOrError(gotMetadata ? (sawDarkOnly ? "dark_only" : "not_ready") : "not_ready");
      }, 14000);

      v.addEventListener("error", function () {
        finishWithBestOrError("decode_error");
      });

      v.addEventListener(
        "loadedmetadata",
        function () {
          gotMetadata = true;
          const dur = isFinite(v.duration) && v.duration > 0 ? v.duration : 0;
          // Build deduplicated seek timestamps safe for very short clips (< 2s) and long clips
          let rawTargets = [];
          if (dur <= 0) {
            rawTargets = [0.2];
          } else if (dur <= 2.2) {
            rawTargets = [dur * 0.25, dur * 0.55, dur * 0.8];
          } else {
            rawTargets = [
              Math.min(dur * 0.2, 22),
              Math.min(dur * 0.38, 45),
              Math.min(dur * 0.58, 70),
              Math.min(1.4, dur * 0.12),
            ];
          }
          const targets = [];
          rawTargets.forEach(function (t) {
            const clamped = Math.max(0.08, Math.min(t, Math.max(0.08, dur - 0.12)));
            if (!targets.some(function (prev) { return Math.abs(prev - clamped) < 0.22; })) {
              targets.push(clamped);
            }
          });
          if (targets.length === 0) targets.push(0.1);

          let idx = 0;

          function evaluateCurrentFrame() {
            if (v.videoWidth === 0 || v.videoHeight === 0 || v.readyState < 2) return false;
            const canvas = renderVideoToCanvas(v, 960);
            if (!canvas) return false;
            const st = scoreCanvasFrame(canvas);
            if (st.mean < 14 && st.stddev < 10) {
              sawDarkOnly = true;
              return false;
            }
            const score = st.stddev * 1.45 + (st.mean >= 24 && st.mean <= 232 ? 38 : 0);
            const focus = v.videoHeight > v.videoWidth ? "50% 20%" : "50% 35%";
            if (!best || score > best.score) {
              best = { canvas: canvas, score: score, focus: focus, mean: st.mean, stddev: st.stddev };
            }
            return st.mean >= 34 && st.mean <= 224 && st.stddev >= 24;
          }

          function seekNext() {
            clearTimeout(seekTimer);
            if (idx >= targets.length) {
              finishWithBestOrError(sawDarkOnly ? "dark_only" : "not_ready");
              return;
            }
            const nextT = targets[idx++];
            // Avoid seeking to exact current position where 'seeked' would not fire
            if (Math.abs(v.currentTime - nextT) < 0.04) {
              if (evaluateCurrentFrame()) {
                idx = targets.length;
              }
              seekNext();
              return;
            }
            seekTimer = setTimeout(function () {
              // Single seek timed out; continue to next timestamp (or use best frame already found)
              seekNext();
            }, 4200);
            try {
              v.currentTime = nextT;
            } catch (_e) {
              seekNext();
            }
          }

          v.addEventListener("seeked", function () {
            clearTimeout(seekTimer);
            if (evaluateCurrentFrame()) {
              idx = targets.length;
            }
            seekNext();
          });

          seekNext();
        },
        { once: true }
      );

      v.src = fileUrl;
    });
  }

  function reportPosterError(mediaId, code) {
    const fd = new FormData();
    fd.append("code", code || "decode_error");
    return fetch("/api/media/" + mediaId + "/poster-error", { method: "POST", body: fd })
      .then(function (r) { return r.json(); })
      .catch(function () { return null; });
  }

  function updatePosterProgressWidgets(prog) {
    if (!prog) return;
    document.querySelectorAll("[data-poster-summary]").forEach(function (el) {
      el.innerHTML =
        "<strong>" + prog.ready_videos + "/" + prog.total_videos + " clip</strong> có ảnh bìa" +
        (prog.pending_videos > 0 ? " · còn thiếu <strong>" + prog.pending_videos + "</strong>" : " · đã đủ tất cả") +
        (prog.failed_count > 0 ? ' · <span style="color:var(--warn-ink);">cần thử lại ' + prog.failed_count + "</span>" : "");
    });
    document.querySelectorAll("[data-poster-bar]").forEach(function (bar) {
      bar.style.width = (prog.percent || 0) + "%";
    });
  }

  let batchAbortRequested = false;

  document.querySelectorAll("[data-batch-stop]").forEach(function (stopBtn) {
    stopBtn.addEventListener("click", function () {
      batchAbortRequested = true;
      stopBtn.disabled = true;
      stopBtn.textContent = "Đang dừng…";
    });
  });

  document.querySelectorAll("[data-batch-posters]").forEach(function (btn) {
    btn.addEventListener("click", async function () {
      const limit = parseInt(btn.dataset.batchLimit || "20", 10);
      const mode = btn.dataset.batchMode === "failed" ? "failed" : "pending";
      const runAll = btn.dataset.batchAll === "1";
      const statusEl = document.querySelector("[data-batch-status]");
      const allBtns = document.querySelectorAll("[data-batch-posters]");
      const stopBtns = document.querySelectorAll("[data-batch-stop]");

      batchAbortRequested = false;
      allBtns.forEach(function (b) { b.disabled = true; });
      stopBtns.forEach(function (b) { b.classList.remove("hidden"); b.disabled = false; b.textContent = "Dừng"; });

      if (statusEl) {
        statusEl.classList.remove("hidden");
        statusEl.textContent = mode === "failed" ? "Đang tải danh sách clip cần thử lại…" : "Đang lấy danh sách clip chưa có ảnh bìa…";
      }

      let totalCreated = 0;
      let totalFailed = 0;
      let failedDetails = [];
      let lastProg = null;

      try {
        while (!batchAbortRequested) {
          const res = await fetch("/api/posters/candidates?limit=" + limit + "&mode=" + mode);
          const data = await res.json();
          lastProg = data.progress || lastProg;
          const items = data.items || [];
          if (items.length === 0) break;

          for (let i = 0; i < items.length; i++) {
            if (batchAbortRequested) break;
            const item = items[i];
            if (statusEl) {
              statusEl.textContent =
                "Đang tạo ảnh bìa (" + (totalCreated + totalFailed + 1) + " — lô " + (i + 1) + "/" + items.length + "): " +
                item.display_title + "…";
            }
            const captured = await captureBestFrameForUrl(item.file_url);
            if (captured && captured.ok && captured.blob) {
              try {
                const up = await uploadPosterBlob(item.id, captured.blob, "auto", captured.focus);
                if (up && up.ok && !up.skipped) {
                  totalCreated++;
                } else if (up && up.reason === "dark_frame") {
                  totalFailed++;
                  failedDetails.push({ id: item.id, title: item.display_title, code: "dark_only" });
                  await reportPosterError(item.id, "dark_only");
                } else if (!up || !up.ok) {
                  totalFailed++;
                  failedDetails.push({ id: item.id, title: item.display_title, code: "save_error" });
                  await reportPosterError(item.id, "save_error");
                }
              } catch (_uploadErr) {
                totalFailed++;
                failedDetails.push({ id: item.id, title: item.display_title, code: "save_error" });
                await reportPosterError(item.id, "save_error");
              }
            } else {
              const errCode = (captured && captured.errorCode) || "decode_error";
              totalFailed++;
              failedDetails.push({ id: item.id, title: item.display_title, code: errCode });
              await reportPosterError(item.id, errCode);
            }
          }

          const pRes = await fetch("/api/posters/progress");
          lastProg = await pRes.json();
          updatePosterProgressWidgets(lastProg);

          if (!runAll || mode === "failed") break;
        }

        if (statusEl) {
          const remPending = lastProg ? lastProg.pending_videos : 0;
          const remFailed = lastProg ? lastProg.failed_count : totalFailed;
          statusEl.innerHTML =
            (batchAbortRequested ? "Đã tạm dừng: " : "Hoàn tất: ") +
            "tạo được <strong>+" + totalCreated + "</strong> ảnh bìa · " +
            "còn thiếu <strong>" + remPending + "</strong> · " +
            "cần thử lại <strong>" + remFailed + "</strong>. " +
            '<a href="' + window.location.pathname + window.location.search + '">Tải lại trang để xem ảnh mới →</a>';
        }
      } catch (_err) {
        if (statusEl) statusEl.textContent = "Có lỗi khi tạo ảnh bìa theo lô. Bạn vẫn có thể thử lại hoặc đặt thủ công ở từng clip.";
      } finally {
        allBtns.forEach(function (b) { b.disabled = false; });
        stopBtns.forEach(function (b) { b.classList.add("hidden"); });
      }
    });
  });

  // 5. Open / Reveal original local file (media & documents) on Windows
  document.addEventListener("click", function (e) {
    const revealMediaBtn = e.target.closest("[data-reveal-media]");
    if (revealMediaBtn) {
      const mediaId = revealMediaBtn.dataset.revealMedia;
      revealMediaBtn.disabled = true;
      fetch("/api/media/" + mediaId + "/reveal", { method: "POST" })
        .then(function (r) { return r.json(); })
        .then(function () {
          revealMediaBtn.disabled = false;
          revealMediaBtn.textContent = "Đã mở thư mục";
        })
        .catch(function () {
          revealMediaBtn.disabled = false;
        });
      return;
    }

    const openDocBtn = e.target.closest("[data-open-doc]");
    if (openDocBtn) {
      const docId = openDocBtn.dataset.openDoc;
      const orig = openDocBtn.textContent;
      openDocBtn.disabled = true;
      fetch("/api/documents/" + docId + "/open", { method: "POST" })
        .then(function (r) {
          if (!r.ok) throw new Error("not_found");
          return r.json();
        })
        .then(function () {
          openDocBtn.disabled = false;
          openDocBtn.textContent = "Đã mở tệp ✓";
          setTimeout(function () { openDocBtn.textContent = orig; }, 2000);
        })
        .catch(function () {
          openDocBtn.disabled = false;
          openDocBtn.textContent = "Tệp không khả dụng";
        });
      return;
    }

    const revealDocBtn = e.target.closest("[data-reveal-doc]");
    if (revealDocBtn) {
      const docId = revealDocBtn.dataset.revealDoc;
      const orig = revealDocBtn.textContent;
      revealDocBtn.disabled = true;
      fetch("/api/documents/" + docId + "/reveal", { method: "POST" })
        .then(function (r) {
          if (!r.ok) throw new Error("not_found");
          return r.json();
        })
        .then(function () {
          revealDocBtn.disabled = false;
          revealDocBtn.textContent = "Đã mở Explorer ✓";
          setTimeout(function () { revealDocBtn.textContent = orig; }, 2000);
        })
        .catch(function () {
          revealDocBtn.disabled = false;
          revealDocBtn.textContent = "Tệp không khả dụng";
        });
    }
  });

  // 6. Multi-clip Album Switcher (W3C WAI-ARIA Tabs Pattern with roving tabindex & Arrow/Home/End keys)
  const stageRoot = document.querySelector("[data-media-stage]");
  if (stageRoot) {
    const panels = Array.from(stageRoot.querySelectorAll("[data-stage-panel]"));
    const tabs = Array.from(stageRoot.querySelectorAll("[data-stage-tab]"));
    const counterEl = stageRoot.querySelector("[data-stage-counter]");
    const activeTitleEl = stageRoot.querySelector("[data-stage-active-title]");
    const prevBtn = stageRoot.querySelector("[data-stage-prev]");
    const nextBtn = stageRoot.querySelector("[data-stage-next]");
    let currentIdx = 0;

    function showIndex(idx, moveFocusToTab) {
      if (panels.length === 0) return;
      currentIdx = (idx + panels.length) % panels.length;

      panels.forEach(function (panel, i) {
        const video = panel.querySelector("video");
        const img = panel.querySelector("img");
        if (i === currentIdx) {
          panel.classList.remove("hidden");
          if (video && !video.getAttribute("src") && video.dataset.src) {
            video.setAttribute("src", video.dataset.src);
          }
          if (img && !img.getAttribute("src") && img.dataset.src) {
            img.setAttribute("src", img.dataset.src);
          }
          if (video) attachVideoHandlers(video);
        } else {
          // Ensure hidden players NEVER continue playing audio or video
          if (video) {
            if (!video.paused) video.pause();
          }
          panel.classList.add("hidden");
        }
      });

      tabs.forEach(function (tab, i) {
        const active = i === currentIdx;
        tab.classList.toggle("is-active", active);
        tab.setAttribute("aria-selected", active ? "true" : "false");
        tab.setAttribute("tabindex", active ? "0" : "-1");
        if (active && moveFocusToTab) {
          tab.focus();
          tab.scrollIntoView({ behavior: "smooth", block: "nearest", inline: "nearest" });
        }
      });

      if (counterEl) {
        counterEl.textContent = (currentIdx + 1) + " / " + panels.length;
      }
      if (activeTitleEl && panels[currentIdx]) {
        activeTitleEl.textContent = panels[currentIdx].dataset.itemTitle || "";
      }
    }

    tabs.forEach(function (tab, i) {
      tab.addEventListener("click", function () {
        showIndex(i, false);
      });
      tab.addEventListener("keydown", function (e) {
        if (e.key === "ArrowRight") {
          e.preventDefault();
          showIndex(currentIdx + 1, true);
        } else if (e.key === "ArrowLeft") {
          e.preventDefault();
          showIndex(currentIdx - 1, true);
        } else if (e.key === "Home") {
          e.preventDefault();
          showIndex(0, true);
        } else if (e.key === "End") {
          e.preventDefault();
          showIndex(panels.length - 1, true);
        }
      });
    });

    if (prevBtn) prevBtn.addEventListener("click", function () { showIndex(currentIdx - 1, false); });
    if (nextBtn) nextBtn.addEventListener("click", function () { showIndex(currentIdx + 1, false); });

    showIndex(0, false);
  }

  // 7. Post Editor: Media Picker, Reorder, Remove & Live Preview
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
            '<div class="kicker"><span class="kicker-accent">Xem trước</span> · <span>' + count + ' media đính kèm</span></div>' +
            '<h2 class="article-title" style="font-size:1.55rem;margin-top:0.4rem">' + escapeHtml(title) + '</h2>' +
            (summary ? '<p class="article-lead">' + escapeHtml(summary) + '</p>' : '') +
            (body ? '<div class="prose"><p>' + escapeHtml(body) + '</p></div>' : '') +
            (saved
              ? '<div class="saved-notes-section" style="margin-top:1.1rem"><div class="saved-notes-label">' +
                escapeHtml(savedLabel) + '</div><p class="saved-block-para" style="margin-top:0.6rem">' +
                escapeHtml(saved) + '</p></div>'
              : '') +
            (source ? '<p class="field-hint" style="margin-top:0.8rem">Nguồn: ' + escapeHtml(source) + '</p>' : '');
        }
      });
    }
  }

  // 7. Gentle non-intrusive live Drive change notifications
  const liveBanner = document.querySelector("[data-live-changes-banner]");
  const watchIntervalSec = parseInt(document.body.dataset.watchInterval || "0", 10);
  let lastSeenChangeId = parseInt(document.body.dataset.initialChangeId || "0", 10);
  const startupChangeId = parseInt(document.body.dataset.startupChangeId || "0", 10);

  function getDismissedChangeId() {
    try {
      return parseInt(window.sessionStorage.getItem("luy_dismissed_change_id") || "0", 10) || 0;
    } catch (_e) {
      return 0;
    }
  }

  function setDismissedChangeId(id) {
    try {
      window.sessionStorage.setItem("luy_dismissed_change_id", String(id));
    } catch (_e) {
      // ignore storage restrictions
    }
  }

  function renderLiveChangeBanner(ev, prefixText) {
    if (!liveBanner || !ev || !ev.summary) return;
    if (ev.event_id <= getDismissedChangeId()) return;

    const linksHtml = (ev.links || [])
      .map(function (lk) {
        return '<a class="btn btn-sm btn-primary" href="' + escapeHtml(lk.url) + '" data-live-jump="' + ev.event_id + '">' + escapeHtml(lk.label) + "</a>";
      })
      .join(" ");

    liveBanner.innerHTML =
      '<div class="live-change-text"><strong>' + escapeHtml(prefixText) + "</strong> " + escapeHtml(ev.summary) + "</div>" +
      '<div class="live-change-actions">' +
        linksHtml +
        '<button type="button" class="live-change-dismiss" aria-label="Đóng thông báo" title="Đóng thông báo" data-live-dismiss="' + ev.event_id + '">✕</button>' +
      "</div>";
    liveBanner.classList.remove("hidden");

    const dismissBtn = liveBanner.querySelector("[data-live-dismiss]");
    if (dismissBtn) {
      dismissBtn.addEventListener("click", function () {
        setDismissedChangeId(ev.event_id);
        liveBanner.classList.add("hidden");
      });
    }
    liveBanner.querySelectorAll("[data-live-jump]").forEach(function (a) {
      a.addEventListener("click", function () {
        setDismissedChangeId(ev.event_id);
      });
    });
  }

  if (liveBanner && startupChangeId > 0 && startupChangeId > getDismissedChangeId()) {
    fetch("/api/changes?since=" + Math.max(0, startupChangeId - 1))
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (data && data.has_new && data.event) {
          renderLiveChangeBanner(data.event, "Vừa phát hiện khi mở ứng dụng:");
        }
      })
      .catch(function () {});
  }

  if (liveBanner && watchIntervalSec > 0) {
    const pollMs = Math.max(5, watchIntervalSec) * 1000;
    window.setInterval(function () {
      if (document.hidden) return;
      fetch("/api/changes?since=" + lastSeenChangeId)
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) {
          if (!data) return;
          if (data.event_id && data.event_id > lastSeenChangeId) {
            lastSeenChangeId = data.event_id;
          }
          if (data.has_new && data.event) {
            renderLiveChangeBanner(data.event, "Kho Drive vừa có tệp mới:");
          }
        })
        .catch(function () {});
    }, pollMs);
  }

  // 8. Excel Custom Cover Picker Modal (upload from PC or pick from vault + focus + reset)
  const coverModal = document.querySelector("[data-excel-cover-modal]");
  if (coverModal) {
    const titleEl = coverModal.querySelector("[data-cover-modal-title]");
    const sourceEl = coverModal.querySelector("[data-cover-modal-source-label]");
    const imgEl = coverModal.querySelector("[data-cover-modal-img]");
    const focusBar = coverModal.querySelector("[data-cover-focus-bar]");
    const dropzone = coverModal.querySelector("[data-cover-dropzone]");
    const fileInput = coverModal.querySelector("[data-cover-file-input]");
    const fileTrigger = coverModal.querySelector("[data-cover-file-trigger]");
    const statusEl = coverModal.querySelector("[data-cover-modal-status]");
    const resetBtn = coverModal.querySelector("[data-cover-reset]");
    const vaultSearch = coverModal.querySelector("[data-cover-vault-search]");
    const vaultGrid = coverModal.querySelector("[data-cover-vault-grid]");

    let activeDocId = "";
    let activeFocus = "50% 0%";
    let activeSource = "auto";
    let vaultTimer = null;
    let vaultLoaded = false;

    function syncCoverUi(docId, previewUrl, source, focus) {
      activeSource = source || "auto";
      activeFocus = focus || (activeSource === "custom" ? "50% 25%" : "50% 0%");

      if (imgEl) {
        imgEl.src = previewUrl;
        imgEl.style.setProperty("--poster-focus", activeFocus);
      }
      if (sourceEl) {
        sourceEl.textContent = activeSource === "custom" ? "Ảnh tự chọn" : "Ảnh bảng tự động";
      }
      if (resetBtn) {
        resetBtn.classList.toggle("hidden", activeSource !== "custom");
      }
      if (focusBar) {
        focusBar.classList.toggle("hidden", activeSource !== "custom");
        focusBar.querySelectorAll("[data-cover-focus]").forEach(function (btn) {
          btn.classList.toggle("is-active", btn.dataset.coverFocus === activeFocus);
        });
      }

      // Live-update all card & detail images on the current page
      document.querySelectorAll('[data-doc-preview-img="' + docId + '"]').forEach(function (el) {
        el.src = previewUrl;
        el.style.setProperty("--poster-focus", activeFocus);
      });
      document.querySelectorAll('[data-open-cover-picker="' + docId + '"]').forEach(function (btn) {
        btn.dataset.previewUrl = previewUrl;
        btn.dataset.previewSource = activeSource;
        btn.dataset.previewFocus = activeFocus;
      });
    }

    function setModalStatus(text, isError) {
      if (!statusEl) return;
      statusEl.textContent = text;
      statusEl.style.color = isError ? "var(--err-ink)" : "var(--ok-ink)";
    }

    async function applyCoverFormData(fd, pendingMsg, doneMsg) {
      if (!activeDocId) return;
      setModalStatus(pendingMsg, false);
      try {
        const res = await fetch("/api/documents/" + activeDocId + "/cover", {
          method: "POST",
          body: fd,
        });
        const data = await res.json();
        if (!res.ok || !data.ok) {
          throw new Error((data && data.detail) || "Không thể lưu ảnh bìa.");
        }
        syncCoverUi(activeDocId, data.preview_url, data.preview_source, data.preview_focus);
        setModalStatus(doneMsg, false);
      } catch (err) {
        setModalStatus((err && err.message) || "Không thể lưu ảnh bìa.", true);
      }
    }

    function loadVaultCovers(query) {
      if (!vaultGrid) return;
      vaultGrid.innerHTML = '<div class="field-hint" style="grid-column:1/-1;">Đang tải ảnh từ kho…</div>';
      fetch("/api/media/covers?q=" + encodeURIComponent(query || "") + "&limit=24")
        .then(function (r) { return r.json(); })
        .then(function (data) {
          vaultLoaded = true;
          vaultGrid.innerHTML = "";
          const items = (data && data.items) || [];
          if (items.length === 0) {
            vaultGrid.innerHTML = '<div class="field-hint" style="grid-column:1/-1;">Không thấy ảnh/clip nào khớp.</div>';
            return;
          }
          items.forEach(function (item) {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "cover-vault-item";
            btn.title = item.display_title + " (" + item.collection_label + ")";
            btn.innerHTML =
              '<div class="poster-frame">' +
                '<img src="' + escapeHtml(item.poster_url) + '" alt="" loading="lazy" style="--poster-focus:' + escapeHtml(item.poster_focus || "50% 25%") + ';">' +
              '</div>' +
              '<span class="cover-vault-item-title">' + escapeHtml(item.display_title) + "</span>";
            btn.addEventListener("click", function () {
              const fd = new FormData();
              fd.append("media_id", String(item.id));
              applyCoverFormData(fd, "Đang áp dụng ảnh từ kho…", "Đã cập nhật ảnh bìa từ kho Lụy AKB ✓");
            });
            vaultGrid.appendChild(btn);
          });
        })
        .catch(function () {
          vaultGrid.innerHTML = '<div class="field-hint" style="grid-column:1/-1;">Không tải được danh sách ảnh.</div>';
        });
    }

    document.addEventListener("click", function (e) {
      const openBtn = e.target.closest("[data-open-cover-picker]");
      if (openBtn) {
        activeDocId = openBtn.dataset.openCoverPicker || "";
        if (titleEl) titleEl.textContent = openBtn.dataset.docTitle || "Workbook Excel";
        syncCoverUi(
          activeDocId,
          openBtn.dataset.previewUrl || "/documents/" + activeDocId + "/preview",
          openBtn.dataset.previewSource || "auto",
          openBtn.dataset.previewFocus || "50% 0%"
        );
        if (statusEl) statusEl.textContent = "";
        if (fileInput) fileInput.value = "";
        if (!vaultLoaded) loadVaultCovers("");
        if (typeof coverModal.showModal === "function") {
          coverModal.showModal();
        } else {
          coverModal.setAttribute("open", "open");
        }
        return;
      }

      if (e.target.closest("[data-cover-modal-close]")) {
        if (typeof coverModal.close === "function") coverModal.close();
        else coverModal.removeAttribute("open");
      }
    });

    // Click backdrop to close
    coverModal.addEventListener("click", function (e) {
      if (e.target === coverModal && typeof coverModal.close === "function") {
        coverModal.close();
      }
    });

    if (fileTrigger && fileInput) {
      fileTrigger.addEventListener("click", function () {
        fileInput.click();
      });
      fileInput.addEventListener("change", function () {
        if (!fileInput.files || !fileInput.files[0]) return;
        const fd = new FormData();
        fd.append("file", fileInput.files[0]);
        applyCoverFormData(fd, "Đang tải và lưu ảnh bìa…", "Đã lưu ảnh bìa mới ✓");
      });
    }

    if (dropzone) {
      ["dragenter", "dragover"].forEach(function (evName) {
        dropzone.addEventListener(evName, function (e) {
          e.preventDefault();
          dropzone.classList.add("is-dragover");
        });
      });
      ["dragleave", "drop"].forEach(function (evName) {
        dropzone.addEventListener(evName, function (e) {
          e.preventDefault();
          dropzone.classList.remove("is-dragover");
        });
      });
      dropzone.addEventListener("drop", function (e) {
        const files = e.dataTransfer && e.dataTransfer.files;
        if (!files || !files[0]) return;
        const fd = new FormData();
        fd.append("file", files[0]);
        applyCoverFormData(fd, "Đang tải và lưu ảnh bìa…", "Đã lưu ảnh bìa mới ✓");
      });
    }

    if (focusBar) {
      focusBar.addEventListener("click", function (e) {
        const btn = e.target.closest("[data-cover-focus]");
        if (!btn) return;
        const fd = new FormData();
        fd.append("focus", btn.dataset.coverFocus || "50% 25%");
        applyCoverFormData(fd, "Đang lưu khung ảnh…", "Đã lưu vị trí căn khung ✓");
      });
    }

    if (resetBtn) {
      resetBtn.addEventListener("click", async function () {
        if (!activeDocId) return;
        setModalStatus("Đang khôi phục ảnh bảng tính tự động…", false);
        try {
          const res = await fetch("/api/documents/" + activeDocId + "/cover", { method: "DELETE" });
          const data = await res.json();
          if (!res.ok || !data.ok) throw new Error("Không thể khôi phục.");
          syncCoverUi(activeDocId, data.preview_url, data.preview_source, data.preview_focus);
          setModalStatus("Đã quay về ảnh bảng tính tự động ✓", false);
        } catch (_err) {
          setModalStatus("Không thể khôi phục ảnh bảng tính.", true);
        }
      });
    }

    if (vaultSearch) {
      vaultSearch.addEventListener("input", function () {
        clearTimeout(vaultTimer);
        vaultTimer = setTimeout(function () {
          loadVaultCovers(vaultSearch.value);
        }, 200);
      });
    }
  }
})();
