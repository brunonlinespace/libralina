"""Libralina operations and controller. The host owns all routine widgets."""
from dataclasses import asdict
from copy import deepcopy
import json
from pathlib import Path
from threading import Event
from PyQt6.QtCore import Qt, QSettings, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QVBoxLayout, QCheckBox, QFileDialog, QMessageBox, QTreeWidgetItem
from .core import (CatalogDB, PoliteClient, FORMAT_PRIORITY, Cancelled, check_cancel, pick_format,
                   download_book, export_to_calibre, available_formats, diagnostic, LOOKUP_BUDGET,
                   availability_label, download_candidate, unavailable_reason, public_url)
from .sources import ADAPTERS, resolve_formats
from .search import search_many, NAMES, source_display_name
from .identity import format_assessment

ROLE = Qt.ItemDataRole.UserRole


class Worker(QThread):
    result = pyqtSignal(object)
    progress = pyqtSignal(object)
    problem = pyqtSignal(str)
    activity = pyqtSignal(str)
    outcome = pyqtSignal(str)

    def __init__(self, task, folder, payload, parent=None):
        super().__init__(parent)
        self.task,self.folder,self.payload = task,Path(folder),payload
        self.cancel = Event()

    def stop(self):
        self.cancel.set()

    def run(self):
        failures = 0
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            with CatalogDB(self.folder/"catalog.sqlite") as db, PoliteClient(cancel=self.cancel) as client:
                if self.task == "search":
                    query,sources,limit,include_unavailable = self.payload
                    seen = set()
                    self.activity.emit(f"Searching {len(sources)} repositories (up to four at once). Slow sources do not hold up completed results.")
                    if not include_unavailable:
                        self.activity.emit("Showing offered files and records requiring format checks; known metadata-only and lending records are excluded.")
                    def report(active,done,total):
                        label="Searching " + ", ".join(source_display_name(key) for key in active) if active else "Search finished"
                        self.progress.emit((f"{done}/{total} — {label}",done,total))
                    for result in search_many(query,sources,limit,self.cancel,progress=report,include_unavailable=include_unavailable,note=self.activity.emit):
                        self.activity.emit(result.summary())
                        if result.error:
                            failures+=1
                            self.problem.emit(f"{source_display_name(result.source)} — {result.error}")
                        for warning in result.warnings:
                            failures+=1
                            self.problem.emit(f"{source_display_name(result.source)} — {warning}")
                        for book in result.books:
                            check_cancel(self.cancel)
                            key=book.source,book.external_id
                            if key in seen:
                                continue
                            seen.add(key)
                            db.upsert_book(book,None,None)
                            self.result.emit(("book",book))
                elif self.task == "download":
                    books,preferred,metadata,skip = self.payload
                    for index,book in enumerate(books,1):
                        check_cancel(self.cancel)
                        self.progress.emit((f"Saving {book.title}",index-1,len(books)))
                        try:
                            if not metadata and book.metadata.get("format_lookup_pending"):
                                self.progress.emit((f"Checking public formats for {book.title}",index-1,len(books)))
                                # Use a short metadata budget, even though a file
                                # transfer may legitimately take much longer.
                                with PoliteClient(cancel=self.cancel,budget=LOOKUP_BUDGET) as lookup:
                                    book=deepcopy(book)
                                    book=resolve_formats(lookup,book)
                                db.upsert_book(book,None,None)
                                self.result.emit(("book_update",book))
                            if not metadata:db.review_existing(book,self.cancel)
                            choice=pick_format(book.formats,preferred)
                            if not metadata and choice and db.exists_source_id(book.source,book.external_id,choice[0],self.cancel):
                                self.activity.emit(f"Already saved: {book.title}")
                            elif not metadata and skip and db.exists_duplicate(book.canonical_key,self.cancel) and not db.exists_source_id(book.source,book.external_id,cancel=self.cancel):
                                self.activity.emit(f"Skipped duplicate title/author: {book.title}")
                            else:
                                saved=download_book(client,book,self.folder/"files",preferred,metadata,
                                    progress=lambda count: self.progress.emit((f"Downloading {book.title} — {count/1048576:.1f} MiB",index-1,len(books))))
                                if saved is None:
                                    raise ValueError(unavailable_reason(book,preferred))
                                path,sha=saved
                                evidence=book.metadata.get("acquisition_saved")
                                db.upsert_book(book,path,sha)
                                if evidence:self.activity.emit(format_assessment(evidence))
                                self.activity.emit(f"Saved {path} — SHA-256 {sha}")
                                if not metadata:self.result.emit(("book_update",book))
                        except Cancelled:
                            raise
                        except Exception as exc:
                            check_cancel(self.cancel)
                            db.record_attempts(book)
                            failures += 1
                            self.problem.emit(f"{NAMES.get(book.source,book.source)} — {book.title}: {diagnostic(exc)}")
                            if book.metadata.get("provider_failure"):
                                self.result.emit(("book_update",book))
                        self.progress.emit((f"Processed {index}/{len(books)}",index,len(books)))
                else:
                    export_to_calibre(db,self.payload,self.cancel,self.activity.emit)
                check_cancel(self.cancel)
                self.result.emit(("library",db.rows()))
            self.outcome.emit("Completed with errors — see Errors" if failures else "Completed")
        except Cancelled:
            self.outcome.emit("Stopped")
        except Exception as exc:
            self.problem.emit(f"{self.task.title()} failed: {exc}")
            self.outcome.emit("Failed — see Errors")


class LibralinaController:
    def initialize_controller(self,host):
        self.host=host
        self.worker=None
        self._closing=False
        self._outcome="Ready"
        self.errors=[]
        self.sources=list(ADAPTERS)
        self.config_directory=Path(host.engine_config_directory)
        self.config_directory.mkdir(parents=True,exist_ok=True)
        self.settings=QSettings(str(self.config_directory/"libralina.conf"), QSettings.Format.IniFormat)
        self._library_path=None

    def restore_operational_settings(self):
        try:
            self.limit.setValue(self.settings.value("limit",5,type=int))
            self.skip_duplicates.setChecked(self.settings.value("skip_duplicates",True,type=bool))
            self.metadata_only.setChecked(self.settings.value("metadata_only",False,type=bool))
            self.include_unavailable.setChecked(self.settings.value("include_unavailable",False,type=bool))
            selected=json.loads(self.settings.value("sources","[]",type=str))
            if isinstance(selected,list) and (selected or self.settings.contains("sources")):
                self.sources=[k for k in ADAPTERS if k in selected]
            self.set_choice_value(self.format_choice,self.settings.value("format","auto",type=str))
        except (TypeError,ValueError):
            self.limit.setValue(5)
        self.folder.setText(self.settings.value("folder",str(Path.home()/"Downloads"/"Libralina"),type=str))
        self.query_edit.setText(self.settings.value("query","",type=str))
        self.source_label()
        self.folder.editingFinished.connect(self.refresh_library)
        self.refresh_library()
        self.update_controls()

    def save_operational_settings(self):
        for key,value in (("limit",self.limit.value()),("sources",json.dumps([k for k in ADAPTERS if k in self.sources])),("format",self.format_choice.currentData()),
                          ("skip_duplicates",self.skip_duplicates.isChecked()),("metadata_only",self.metadata_only.isChecked()),
                          ("include_unavailable",self.include_unavailable.isChecked()),
                          ("folder",self.folder.text()),("query",self.query_edit.text())):
            self.settings.setValue(key,value)
        self.settings.sync()

    def source_label(self):
        self.sources_action.setText(f"Repositories ({len(self.sources)}/{len(ADAPTERS)})…")
        if not self.sources and not self.worker:
            self.status_message.setText("Choose repositories to search.")
        elif self.sources and self.status_message.text()=="Choose repositories to search.":
            self.status_message.setText("Ready")

    def choose_sources(self):
        if self.worker:
            return
        dialog=QDialog(self)
        dialog.setWindowTitle("Choose Repositories — Libralina")
        layout=QVBoxLayout(dialog)
        checks={}
        for key in ADAPTERS:
            box=QCheckBox(NAMES[key],dialog)
            box.setChecked(key in self.sources)
            checks[key]=box
            layout.addWidget(box)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel,dialog)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec()==QDialog.DialogCode.Accepted:
            self.sources=[key for key,box in checks.items() if box.isChecked()]
            self.source_label()
            self._save_settings()
            self.update_controls()
        dialog.deleteLater()

    def library_folder(self):
        if not self.folder.text().strip():
            raise ValueError("Choose a library folder first.")
        return Path(self.folder.text()).expanduser().resolve()

    def choose_folder(self):
        folder=QFileDialog.getExistingDirectory(self,"Choose Library Folder",self.folder.text())
        if folder:
            self.folder.setText(folder)
            self.refresh_library()
            self._save_settings()

    def open_folder(self):
        try:
            folder=self.library_folder()
            folder.mkdir(parents=True,exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
        except Exception as exc:
            self.record_error(str(exc))

    def refresh_library(self):
        if self.worker:
            return
        try:
            folder=self.library_folder()
            path=folder/"catalog.sqlite"
            if path.is_file():
                with CatalogDB(path) as db:
                    rows=db.rows()
            else:
                rows=[]
            self.populate_library(rows)
            self._library_path=folder
        except Exception as exc:
            self.record_error(f"Cannot read library: {exc}")

    def start_search(self):
        self.sources=[key for key in ADAPTERS if key in self.sources]
        self.source_label()
        if self.worker or self._closing or not self.query_edit.text().strip() or not self.sources:
            return
        self.results.clear()
        self.result_preview.clear()
        self.results_heading.setText("Searching repositories…")
        self.log_tabs.setCurrentWidget(self.review_pages["results"])
        self.start_worker("search",(self.query_edit.text().strip(),tuple(self.sources),self.limit.value(),self.include_unavailable.isChecked() or self.metadata_only.isChecked()))

    def selected_books(self):
        if self.log_tabs.currentWidget() is not self.review_pages["results"]:
            return []
        return [item.data(0,ROLE) for item in self.results.selectedItems() if not item.isHidden()]

    def start_download(self):
        if self.worker or self._closing or not self.selected_books():
            return
        fmt=self.format_choice.currentData()
        preferred=FORMAT_PRIORITY if fmt=="auto" else (fmt,)
        books=self.selected_books()
        if not self.metadata_only.isChecked():
            eligible=[book for book in books if download_candidate(book)]
            skipped=len(books)-len(eligible)
            if skipped:
                self.log(f"Excluded {skipped} metadata-only, restricted or lending record(s). Use Save metadata only to keep these records.")
            books=eligible
        if books:
            self.start_worker("download",(tuple(books),preferred,self.metadata_only.isChecked(),self.skip_duplicates.isChecked()))

    def open_source_record(self):
        books=self.selected_books()
        if len(books)!=1:
            return
        url=public_url(books[0].metadata.get("source_url"))
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def export_calibre(self):
        if self.worker or self._closing:
            return
        library=QFileDialog.getExistingDirectory(self,"Choose existing Calibre library (metadata.db)",str(Path.home()))
        if library:
            self.start_worker("calibre",Path(library))

    def start_worker(self,task,payload):
        try:
            folder=self.library_folder()
        except ValueError as exc:
            self.record_error(str(exc))
            return
        self.worker=Worker(task,folder,payload,self)
        self.worker.result.connect(self.worker_result)
        self.worker.progress.connect(self.worker_progress)
        self.worker.problem.connect(self.record_error)
        self.worker.activity.connect(self.log)
        self.worker.outcome.connect(self.worker_outcome)
        self.worker.finished.connect(self.worker_finished)
        self._outcome="Working"
        self.status_message.setText("Working…")
        self.busy_bar.setRange(0,0)
        self._save_settings()
        self.update_controls()
        self.worker.start()

    def worker_result(self,value):
        kind,data=value
        if kind=="book":
            row=QTreeWidgetItem([data.title,", ".join(data.authors),NAMES.get(data.source,data.source),data.year,
                self.format_label(data)])
            row.setData(0,ROLE,data)
            self.results.addTopLevelItem(row)
            self.results_heading.setText(f"{self.results.topLevelItemCount()} result(s)")
        elif kind=="book_update":
            for index in range(self.results.topLevelItemCount()):
                row=self.results.topLevelItem(index)
                previous=row.data(0,ROLE)
                if (previous.source,previous.external_id)==(data.source,data.external_id):
                    row.setData(0,ROLE,data)
                    row.setText(4,self.format_label(data))
                    if row.isSelected():
                        self.result_details()
                    break
        else:
            self.populate_library(data)
        self.update_counts()
        self.filter_rows()

    @staticmethod
    def format_label(book):
        return availability_label(book)

    def populate_library(self,rows):
        self.library.clear()
        self.library_preview.clear()
        for book in rows:
            local=book.get("local_path") or ""
            meta=book.get("metadata_path") or ""
            status="Downloaded" if local and Path(local).is_file() else "Missing file" if local else "Metadata saved" if meta and Path(meta).is_file() else "Metadata"
            if local and Path(local).is_file() and book.get("identity_status"):
                status=book["identity_status"]
            row=QTreeWidgetItem([book["title"],", ".join(json.loads(book["authors"])),source_display_name(book["source"]),status,local or meta])
            row.setData(0,ROLE,book)
            self.library.addTopLevelItem(row)
        self.update_counts()
        self.filter_rows()

    def result_details(self):
        selected=self.results.selectedItems()
        self.result_preview.setPlainText(json.dumps(asdict(selected[0].data(0,ROLE)),ensure_ascii=False,indent=2) if selected else "")

    def library_details(self):
        selected=self.library.selectedItems()
        if not selected:
            self.library_preview.clear()
            return
        book=dict(selected[0].data(0,ROLE))
        try:
            book["raw_json"]=json.loads(book["raw_json"])
        except (ValueError,TypeError):
            pass
        self.library_preview.setPlainText(json.dumps(book,ensure_ascii=False,indent=2))

    def open_library_item(self,item,column=0):
        record=item.data(0,ROLE)
        path=record.get("local_path") or record.get("metadata_path")
        if path and Path(path).is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).parent)))

    def filter_rows(self,*_):
        needle=self.search.text().casefold()
        for tree in (self.results,self.library):
            for i in range(tree.topLevelItemCount()):
                row=tree.topLevelItem(i)
                hidden=bool(needle) and not any(needle in row.text(c).casefold() for c in range(tree.columnCount()))
                if hidden and row.isSelected():
                    row.setSelected(False)
                row.setHidden(hidden)
        self.update_controls()

    def focus_filter(self):
        self.show_review_action.setChecked(True)
        self.toggle_review()
        self.search.setFocus()
        self.search.selectAll()

    def worker_progress(self,value):
        label,done,total=value
        self.status_message.setText(label)
        self.busy_bar.setRange(0,total)
        self.busy_bar.setValue(done)

    def worker_outcome(self,message):
        self._outcome=message

    def worker_finished(self):
        worker,self.worker=self.worker,None
        if worker:
            if worker.task=="search" and not self.results.topLevelItemCount():
                self.results_heading.setText("Search stopped" if self._outcome=="Stopped" else "No results — see Activity and Errors")
            worker.deleteLater()
        self._set_progress_idle()
        self.status_message.setText(self._outcome)
        self.log(self._outcome)
        self.refresh_library()
        self.update_controls()

    def log(self,message):
        self.activity_log.appendPlainText(str(message))

    def record_error(self,message):
        self.errors.append(str(message))
        self.error_log.appendPlainText(str(message))
        self.update_counts()

    def update_counts(self):
        for key,widget,count in (("results",self.book_count,self.results.topLevelItemCount()),
                                  ("library",self.library_count,self.library.topLevelItemCount()),
                                  ("errors",self.error_count,len(self.errors))):
            label=key.capitalize()
            widget.setText(f"{label}: {count}")
            self.log_tabs.setTabText(self._review_index(key),f"{label} ({count})")

    def update_controls(self,*_):
        if not hasattr(self,"results") or not hasattr(self,"busy_bar"):
            return
        running=self.worker is not None
        ready=not running and not self._closing
        self.start_action.setEnabled(ready and bool(self.query_edit.text().strip()) and bool(self.sources))
        books=self.selected_books()
        self.download_action.setEnabled(ready and bool(books) and (self.metadata_only.isChecked() or any(download_candidate(book) for book in books)))
        self.source_record_action.setEnabled(ready and len(books)==1 and bool(public_url(books[0].metadata.get("source_url"))))
        self.stop_action.setEnabled(running and not self.worker.cancel.is_set())
        self._sync_primary_toggle_button(running)
        for a in (self.sources_action,self.choose_folder_action,self.refresh_library_action,self.calibre_action):
            a.setEnabled(ready)
        for widget in (self.folder,self.limit,self.format_choice,self.skip_duplicates,self.metadata_only,self.include_unavailable):
            widget.setEnabled(ready)
        self.download_action.setText("Save Selected Metadata" if self.metadata_only.isChecked() else "Download Selected")

    def stop(self):
        if self.worker:
            self.worker.stop()
            self.status_message.setText("Stopping — waiting for active connections…")
            self.update_controls()

    def discard_failed_initialization(self):
        self.stop_initialization_timers()

    def operation_active(self):
        return self.worker is not None

    def begin_shutdown(self):
        self._closing=True
        self.dismiss_engine_notifications()
        self._save_settings()
        self.stop()

    def shutdown_ready(self):
        return self.worker is None

    def finalize_shutdown(self):
        pass

    def finish_after_event_loop(self):
        self.wait_for_completion_signal(self.worker)
