"""Libralina's descriptor: every normal workspace widget is supplied by Felina."""
def describe_workspace():
    from felina_fetcher.engine_api import (ActionSpec, MenuSpec, SourceSpec, FieldSpec,
        ConfigurationSpec, ReviewSpec, PreviewSpec, StatusSpec, WorkspaceSpec)
    from .workspace import LibralinaController
    actions = (
        ActionSpec("choose_folder_action", "Choose Library Folder…", "choose_folder", "Ctrl+Shift+O"),
        ActionSpec("open_folder_action", "Open Library Folder", "open_folder", "Ctrl+O"),
        ActionSpec("refresh_library_action", "Refresh Library", "refresh_library"),
        ActionSpec("calibre_action", "Export to Calibre…", "export_calibre"),
        ActionSpec("filter_action", "Filter Results", "focus_filter", "Ctrl+F"),
        ActionSpec("start_action", "Search", "start_search", "F5"),
        ActionSpec("download_action", "Download Selected", "start_download"),
        ActionSpec("stop_action", "Stop", "stop", "Shift+F5", additional_shortcuts=("Esc",)),
        ActionSpec("sources_action", "Repositories…", "choose_sources"),
        ActionSpec("source_record_action", "Open Source Record", "open_source_record"),
    )
    tree = dict(extended_selection=True, flat_tree=True, alternating_rows=True, all_columns_focus=True)
    return WorkspaceSpec("libralina", LibralinaController,
        SourceSpec("Search:", "Title, author or subject…", "query_edit", on_submit="start_search",
                   text_changed_callback="update_controls"),
        ConfigurationSpec("LIBRARY", (
            FieldSpec("source_button", "Repositories", "action", action="sources_action"),
            FieldSpec("limit", "Results per repository", "integer", minimum=1, maximum=100),
            FieldSpec("format_choice", "Format", "choice", choices=(("Auto", "auto"), ("EPUB","epub"), ("PDF","pdf"),
                ("AZW3","azw3"), ("TXT","txt"), ("HTML","html"), ("KEPUB","kepub")), change_callback="update_controls"),
            FieldSpec("skip_duplicates", "Skip duplicate titles / authors", "check"),
            FieldSpec("metadata_only", "Save metadata only", "check", change_callback="update_controls"),
            FieldSpec("include_unavailable", "Include catalogue-only / lending records", "check"),
        ), destination_label="Library folder:", destination_edit_key="folder", clear_action="",
           export_menu="library_exports_menu", export_label="Export Library", auxiliary_heading="LIBRARY EXPORT"),
        (
            ReviewSpec("results", "Results", "tree", "results", columns=("Title","Author","Repository","Year","Availability / Formats"),
                       widths=(280,180), preview=PreviewSpec("result_preview","Select a result to review its metadata.",
                            "result_details", plain_text=True), selection_callback="update_controls", **tree),
            ReviewSpec("library", "Library", "tree", "library", columns=("Title","Author","Repository","Status","File"),
                       widths=(280,180), preview=PreviewSpec("library_preview","Select a library record to review its metadata.",
                            "library_details", plain_text=True), double_click_callback="open_library_item", **tree),
            ReviewSpec("errors","Errors","log","error_log"),
            ReviewSpec("activity","Activity","log","activity_log"),
        ), actions,
        MenuSpec("&File", ("choose_folder_action","open_folder_action","refresh_library_action",None,
            MenuSpec("Export Library",("calibre_action",),"library_exports_menu"))),
        MenuSpec("&Search", ("start_action","download_action","source_record_action","stop_action",None,"sources_action")),
        (StatusSpec("book_count","Results: 0"),StatusSpec("library_count","Library: 0"),StatusSpec("error_count","Errors: 0")),
        secondary_actions=("download_action",), default_review="results",
        review_heading_key="results_heading", review_heading_text="No search performed",
        review_search_key="search", review_search_placeholder="Filter results or library…",
        review_search_callback="filter_rows", review_changed_callback="update_controls",
        view_entries=("filter_action",), progress_text_visible=True)


def fetch_command(args):
    from .cli import main
    return main(args)
