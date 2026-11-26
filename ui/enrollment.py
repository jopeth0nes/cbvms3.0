"""Student enrollment panel for CBVMS."""

from __future__ import annotations

from core.student_status import CONTACT_FIELDS, validate_contacts, standing_label, suspension_label
from ui.student_management import open_student_details, open_premises_log

from core.academics import display_academics
from ui.academic_fields import AcademicFields
from ui.background_task import BackgroundTask

import gc
import os
import queue
import uuid
from collections import deque
import time
import re
import threading
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from typing import TYPE_CHECKING, Callable

import cv2
import customtkinter as ctk
from ui.scrolling import ScrollableFrame
import numpy as np
from PIL import Image, ImageTk

from core.face_capture import (CaptureSession, FacePreviewTracker, capture_payload, guide_geometry,
                               POSITION_MESSAGE, MAX_FRAME_AGE, CAPTURE_TIMEOUT, STALE_MESSAGE, CaptureValidation)
from core.diagnostics import event
from core.registration_camera import PreviewMetrics

from ui.components import (
    COLOR_ACCENT,
    COLOR_ACCENT_HOVER,
    COLOR_BG,
    COLOR_BORDER,
    COLOR_DANGER,
    COLOR_SAFE,
    COLOR_SURFACE,
    COLOR_TEXT,
    COLOR_TEXT_MUTED,
    COLOR_WARNING,
    CORNER_RADIUS,
    CORNER_RADIUS_LG,
    PADDING,
    PADDING_LG,
    CBVMSCard,
    MirrorController,
    body_font,
    heading_font,
    make_mirror_button,
)

if TYPE_CHECKING:
    from core.recognizer import Recognizer
    from database.db_manager import CBVMSDatabase

PREVIEW_WIDTH = 320
PREVIEW_HEIGHT = 240
PREVIEW_INTERVAL_MS = 33
VALIDATION_INTERVAL = .25

# Guided multi-angle capture order (angle_key, on-screen instruction).
_ANGLES = [
    ("front", "Look straight at the camera"),
    ("left", "Slowly turn your head LEFT"),
    ("right", "Slowly turn your head RIGHT"),
]
_ENROLL_FINISH_TEXT = "✓ All Angles Done — Enroll Student"
_UPDATE_FINISH_TEXT = "✓ All Angles Done — Update Photo"

# Lightweight email sanity check (only applied when an email is provided — it is optional).
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


REGISTER_WITHOUT_TERM = 'Register now, assign term later'


def enrollment_term_options(terms, now=None):
    """Default new enrollments to the published campus term active today."""
    from core.academic_calendar import instant
    at = instant(now)
    options = {}
    current = []
    for term in terms:
        if term.get('publication_state') != 'published' or instant(term['ends_before']) <= at:
            continue
        label = f"{term['semester_name']} · {term['school_year']} (#{term['id']})"
        options[label] = term['id']
        if instant(term['starts_at']) <= at:
            current.append(label)
    if len(current) > 1:
        raise ValueError('Overlapping campus calendar requires administrator review.')
    return options, current[0] if current else REGISTER_WITHOUT_TERM


class EnrollmentPanel(ctk.CTkFrame):
    """Student list with a selected-student summary. Enrolling swaps the panel's center to an
    in-panel flow (details form → guided face capture); Update Photo still uses a modal.

    All photo rendering uses ImageTk.PhotoImage (CTkImage does not display on
    this macOS/CustomTkinter build).
    """

    def __init__(
        self,
        master,
        database: CBVMSDatabase,
        recognizer: Recognizer,
        get_frame: Callable[[], np.ndarray | None],
        username: str = "admin",
        actor_token: str | None = None,
        on_open_suspensions: Callable[[str], None] | None = None,
        get_frame_sample=None,
        **kwargs,
    ) -> None:
        super().__init__(master, fg_color=COLOR_BG, **kwargs)
        self.username = username
        self.actor_token = actor_token
        self._show_archived = False
        self._actor_role = None
        self._bin_page = 0
        self._bin_page_size = 50
        self._bin_total = 0
        self._bin_sort = 'archived_at'
        self.on_open_suspensions = on_open_suspensions
        self.database = database
        self._list_task = BackgroundTask(self)
        self._list_refresh_pending = False
        self._delete_task = BackgroundTask(self)
        self._restore_task = BackgroundTask(self)
        self._purge_task = BackgroundTask(self)
        self.recognizer = recognizer
        self.get_frame = get_frame
        self.get_frame_sample = get_frame_sample
        # Shared by all enrollment/update wizard generations, including closing ones.
        self._capture_inference_lock = threading.Lock()

        self._students: list[dict] = []
        self._selected_pk: int | None = None

        # Enroll-flow-scoped widgets (created when the in-panel enroll flow opens)
        self._entries: dict[str, ctk.CTkEntry] = {}
        self._gender_var: ctk.StringVar | None = None
        self._enroll_status_label: ctk.CTkLabel | None = None
        self._enroll_close: Callable[[], None] | None = None
        self._enroll_screen: ctk.CTkFrame | None = None
        self._update_close = None
        self._enroll_step_chips: list | None = None

        # The panel hosts one full-bleed screen at a time (list ⇄ enroll flow).
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)

        # The summary and table share the full available width.
        self._list_screen = ctk.CTkFrame(self, fg_color=COLOR_BG)
        self._list_screen.grid(row=0, column=0, sticky="nsew")
        self._list_screen.grid_columnconfigure(0, weight=1)
        self._list_screen.grid_rowconfigure(0, weight=1)

        self._build_left_panel()
        self._reload_students()
        self.grid_remove()
        self.after(15000, self._refresh_standing_tags)

    def _refresh_standing_tags(self):
        if self.winfo_ismapped() and self._enroll_screen is None:
            self._reload_students()
        self.after(15000, self._refresh_standing_tags)

    # ------------------------------------------------------------------
    # Student summary and list
    # ------------------------------------------------------------------

    def _build_left_panel(self) -> None:
        left = ctk.CTkFrame(
            self._list_screen,
            fg_color=COLOR_SURFACE,
            corner_radius=CORNER_RADIUS,
            border_width=1,
            border_color=COLOR_BORDER,
        )
        left.grid(row=0, column=0, sticky="nsew")
        left.grid_rowconfigure(4, weight=1)
        left.grid_columnconfigure(0, weight=1)

        header = ctk.CTkFrame(left, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=PADDING, pady=(PADDING, 8))
        header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            header, text="Student Management", font=heading_font(16), text_color=COLOR_TEXT,
        ).grid(row=0, column=0, sticky="w")
        self._enroll_btn = ctk.CTkButton(
            header,
            text="+ Enroll New Student",
            height=32,
            corner_radius=CORNER_RADIUS,
            fg_color=COLOR_ACCENT,
            hover_color=COLOR_ACCENT_HOVER,
            command=self._open_enroll_flow,
        )
        self._enroll_btn.grid(row=0, column=1, sticky="e")
        self._enroll_btn.grid_remove()  # Show only after the staff role is verified.

        self._build_summary_card(left)

        self._search_var = tk.StringVar()
        self._search_var.trace_add("write", lambda *_: self._search_changed())
        search = ctk.CTkEntry(
            left,
            placeholder_text="Search by name or student ID…",
            textvariable=self._search_var,
        )
        search.grid(row=2, column=0, sticky="ew", padx=PADDING, pady=(0, 8))
        filters = ctk.CTkFrame(left, fg_color="transparent")
        filters.grid(row=3, column=0, sticky="ew", padx=PADDING, pady=(0, 8))
        self._status_filter = ctk.CTkOptionMenu(filters,
            values=["All", "Enrolled", "Graduate", "Unenrolled", "Pending verification"],
            command=lambda _: self._apply_filter())
        self._status_filter.pack(side="left")
        ctk.CTkButton(filters, text="Premises Entry Log", width=145,
            command=lambda: open_premises_log(self, self.database)).pack(side="right")

        tree_wrap = ctk.CTkFrame(left, fg_color=COLOR_BG, corner_radius=CORNER_RADIUS)
        tree_wrap.grid(row=4, column=0, sticky="nsew", padx=PADDING, pady=(0, 8))
        tree_wrap.grid_rowconfigure(0, weight=1)
        tree_wrap.grid_columnconfigure(0, weight=1)

        self._configure_tree_style()
        columns = ("name", "student_id", "course", "year_and_section", "gender", "student_status", "suspension", "enrolled_at")
        self._tree = ttk.Treeview(
            tree_wrap,
            columns=columns,
            show="headings",
            style="CBVMS.Treeview",
            selectmode="browse",
        )
        headings = {
            "name": "Name",
            "student_id": "Student ID",
            "course": "Course",
            "year_and_section": "Year & Section",
            "gender": "Gender",
            "student_status": "Status",
            "suspension": "Suspension",
            "enrolled_at": "Date Enrolled",
        }
        widths = {"name": 130, "student_id": 90, "course": 90,
                  "year_and_section": 100, "gender": 65, "student_status": 110, "suspension": 210, "enrolled_at": 100}
        for col in columns:
            self._tree.heading(col, text=headings[col])
            self._tree.column(col, width=widths[col], anchor="w")

        scroll_y = ttk.Scrollbar(tree_wrap, orient="vertical", command=self._tree.yview)
        self._tree.configure(yscrollcommand=scroll_y.set)
        self._tree.grid(row=0, column=0, sticky="nsew")
        scroll_y.grid(row=0, column=1, sticky="ns")
        scroll_x = ttk.Scrollbar(tree_wrap, orient="horizontal", command=self._tree.xview)
        scroll_x.grid(row=1, column=0, sticky="ew")
        self._tree.configure(xscrollcommand=scroll_x.set)
        self._tree.bind("<<TreeviewSelect>>", self._on_row_select)

        footer = ctk.CTkFrame(left, fg_color="transparent")
        footer.grid(row=5, column=0, sticky="ew", padx=PADDING, pady=(0, PADDING))
        footer.grid_columnconfigure(0, weight=1)

        self._count_label = ctk.CTkLabel(
            footer, text="0 students enrolled", font=body_font(12), text_color=COLOR_TEXT_MUTED,
        )
        self._count_label.grid(row=0, column=0, sticky="w")

        self._archive_view_btn = ctk.CTkButton(
            footer, text="Recycle Bin", width=125, height=32, corner_radius=CORNER_RADIUS,
            fg_color=COLOR_BORDER, hover_color=COLOR_ACCENT_HOVER, command=self._toggle_archived_view,
        )
        self._archive_view_btn.grid(row=0, column=2, sticky="e", padx=(8, 0))
        self._archive_view_btn.grid_remove()
        self._bin_sort_menu = ctk.CTkOptionMenu(footer, values=['Moved date', 'Name', 'Student ID'],
            command=self._sort_recycle_bin, width=110)
        self._bin_sort_menu.grid(row=2, column=0, sticky='w')
        self._bin_sort_menu.grid_remove()
        self._bin_page_label = ctk.CTkLabel(footer, text='', font=body_font(11), text_color=COLOR_TEXT_MUTED)
        self._bin_page_label.grid(row=2, column=1, sticky='e')
        self._bin_page_label.grid_remove()
        self._bin_prev_btn = ctk.CTkButton(footer, text='Previous', width=80, height=28,
            command=lambda: self._change_bin_page(-1))
        self._bin_prev_btn.grid(row=2, column=2, sticky='e')
        self._bin_prev_btn.grid_remove()
        self._bin_next_btn = ctk.CTkButton(footer, text='Next', width=65, height=28,
            command=lambda: self._change_bin_page(1))
        self._bin_next_btn.grid(row=2, column=3, sticky='e')
        self._bin_next_btn.grid_remove()

        ctk.CTkButton(
            footer, text="Reload", width=100, height=32, corner_radius=CORNER_RADIUS,
            fg_color=COLOR_BORDER, hover_color=COLOR_ACCENT_HOVER, command=self._reload_students,
        ).grid(row=0, column=1, sticky="e")
        self._status_label = ctk.CTkLabel(
            footer, text="", height=20, font=body_font(12),
            text_color=COLOR_TEXT_MUTED, anchor="w", justify="left", wraplength=500,
        )
        self._status_label.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 0))

    def _edit_selected_details(self):
        if not self._tree.selection():
            self._set_status("Select a student first.", error=True)
            return
        student = self._resolve_selected_student()
        if not student:
            self._set_status("Select a student first.", error=True)
            return
        open_student_details(self, self.database, student["student_id"], self.username, self._reload_students)

    def _open_selected_suspensions(self):
        student = self._resolve_selected_student()
        if student and self.on_open_suspensions:
            self.on_open_suspensions(student["student_id"])

    # ------------------------------------------------------------------
    # Compact selected-student summary
    # ------------------------------------------------------------------

    def _build_summary_card(self, parent) -> None:
        self._summary_card = ctk.CTkFrame(
            parent, fg_color=COLOR_BG, corner_radius=CORNER_RADIUS,
            border_width=1, border_color=COLOR_BORDER,
        )
        self._summary_card.grid(row=1, column=0, sticky="ew", padx=PADDING, pady=(0, 12))
        self._summary_card.grid_columnconfigure(1, weight=1)

        portrait = ctk.CTkFrame(self._summary_card, fg_color="transparent")
        portrait.grid(row=0, column=0, padx=12, pady=12, sticky="n")
        photo_wrap = ctk.CTkFrame(portrait, width=88, height=88, fg_color=COLOR_SURFACE,
                                corner_radius=8)
        photo_wrap.pack()
        photo_wrap.pack_propagate(False)

        # tk.Label (not CTkLabel): CTkLabel.configure(image=None) fails to clear a
        # raw ImageTk image, leaving a deleted student's photo on screen. tk.Label
        # clears reliably with image="".
        self._selected_photo_label = tk.Label(
            photo_wrap, text="No selection",
            bg=COLOR_SURFACE, fg=COLOR_TEXT_MUTED, cursor="",
            font=("Helvetica", 11), bd=0, wraplength=76,
        )
        self._selected_photo_label.pack(fill="both", expand=True, padx=4, pady=4)
        self._selected_photo_label.bind("<Button-1>", lambda _e: self._view_selected_photo())
        self._photo_hint = ctk.CTkLabel(portrait, text="", height=16,
                                      font=body_font(10), text_color=COLOR_TEXT_MUTED)
        self._photo_hint.pack(pady=(4, 0))

        info = ctk.CTkFrame(self._summary_card, fg_color="transparent", width=1)
        info.grid(row=0, column=1, sticky="new", pady=12, padx=(0, 12))
        info.grid_columnconfigure(0, weight=1)
        self._summary_name = ctk.CTkLabel(
            info, text="Select a student", width=1, anchor="w", justify="left",
            font=heading_font(17), text_color=COLOR_TEXT,
        )
        self._summary_identity = ctk.CTkLabel(
            info, text="Choose a row below to view details and actions.", width=1,
            anchor="w", justify="left", font=body_font(12), text_color=COLOR_TEXT_MUTED,
        )
        self._summary_standing = ctk.CTkLabel(
            info, text="", width=1, anchor="w", justify="left",
            font=body_font(12), text_color=COLOR_TEXT_MUTED,
        )
        self._summary_suspension = ctk.CTkLabel(
            info, text="", width=1, anchor="w", justify="left",
            font=body_font(12), text_color=COLOR_TEXT_MUTED,
        )
        labels = (self._summary_name, self._summary_identity,
                  self._summary_standing, self._summary_suspension)
        for row, label in enumerate(labels):
            label.grid(row=row, column=0, sticky="ew")

        def resize_text(event):
            width = max(60, int(self._reverse_widget_scaling(event.width)) - 4)
            for label in labels:
                label.configure(wraplength=width)
        info.bind("<Configure>", resize_text)

        actions = ctk.CTkFrame(self._summary_card, fg_color="transparent")
        actions.grid(row=0, column=2, sticky="ne", padx=(0, 12), pady=12)
        self._details_btn = ctk.CTkButton(
            actions, text="Edit Details", width=185, height=30,
            corner_radius=8, fg_color=COLOR_ACCENT, hover_color=COLOR_ACCENT_HOVER,
            command=self._edit_selected_details, state="disabled",
        )
        self._details_btn.pack(fill="x")
        self._suspensions_btn = ctk.CTkButton(
            actions, text="View Suspensions", width=185, height=30, corner_radius=8,
            fg_color=COLOR_BORDER, hover_color=COLOR_ACCENT_HOVER,
            command=self._open_selected_suspensions, state="disabled",
        )
        if self.on_open_suspensions:
            self._suspensions_btn.pack(fill="x", pady=(6, 0))
        self._update_btn = ctk.CTkButton(
            actions, text="Update Photo", width=185, height=30, corner_radius=8,
            fg_color=COLOR_BORDER, hover_color=COLOR_ACCENT_HOVER,
            command=self._update_selected_photo, state="disabled",
        )
        self._update_btn.pack(fill="x", pady=6)
        self._delete_btn = ctk.CTkButton(
            actions, text="Move to Recycle Bin", width=185, height=30, corner_radius=8,
            fg_color=COLOR_BG, border_width=1, border_color=COLOR_DANGER,
            text_color=COLOR_DANGER, hover_color=COLOR_BORDER,
            command=self._delete_selected, state="disabled",
        )
        self._delete_btn.pack(fill="x")
        self._restore_btn = ctk.CTkButton(actions, text='Restore Student', width=185, height=30,
            corner_radius=8, fg_color=COLOR_ACCENT, hover_color=COLOR_ACCENT_HOVER,
            command=self._restore_selected, state='disabled')
        self._restore_btn.pack(fill='x', pady=(6, 0))
        self._restore_btn.pack_forget()
        self._purge_btn = ctk.CTkButton(actions, text='Delete Permanently', width=185, height=30,
            corner_radius=8, fg_color=COLOR_DANGER, command=self._purge_selected, state='disabled')

    def _configure_tree_style(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(
            "CBVMS.Treeview",
            background=COLOR_BG,
            foreground=COLOR_TEXT,
            fieldbackground=COLOR_BG,
            bordercolor=COLOR_BORDER,
            rowheight=28,
        )
        style.configure(
            "CBVMS.Treeview.Heading",
            background=COLOR_SURFACE,
            foreground=COLOR_TEXT,
            relief="flat",
        )
        style.map(
            "CBVMS.Treeview",
            background=[("selected", COLOR_ACCENT)],
            foreground=[("selected", COLOR_TEXT)],
        )

    # ------------------------------------------------------------------
    # Status helpers
    # ------------------------------------------------------------------

    def _set_status(self, message: str, *, success: bool = False, error: bool = False) -> None:
        color = COLOR_DANGER if error else COLOR_SAFE if success else COLOR_TEXT_MUTED
        self._status_label.configure(text=message, text_color=color)

    def _set_enroll_status(self, message: str, *, success: bool = False, error: bool = False) -> None:
        label = self._enroll_status_label
        if label is None or not label.winfo_exists():
            self._set_status(message, success=success, error=error)
            return
        color = COLOR_DANGER if error else COLOR_SAFE if success else COLOR_TEXT_MUTED
        label.configure(text=message, text_color=color)

    # ------------------------------------------------------------------
    # Data + list
    # ------------------------------------------------------------------

    def _reload_students(self) -> None:
        if self._list_task.busy:
            self._list_refresh_pending = True
            return
        search, bin_sort = self._search_var.get().strip(), self._bin_sort
        bin_offset, bin_limit = self._bin_page*self._bin_page_size, self._bin_page_size
        def read():
            role = None
            total = None
            if self.actor_token:
                actor = self.database.get_staff_session_info(self.actor_token)
                if actor is None:
                    raise PermissionError('Staff session expired; sign in again.')
                role = actor['role']
                if self._show_archived:
                    if role != 'superadmin':
                        raise PermissionError('Only a superadmin may view the Recycle Bin.')
                    result = self.database.get_recycle_bin(self.actor_token,
                        search=search, sort=bin_sort, limit=bin_limit, offset=bin_offset)
                    rows, total = result['rows'], result['total']
                else:
                    rows = self.database.get_management_students(self.actor_token, include_archived=False)
            else:
                rows = self.database.get_all_students(include_archived=False)
            students = [dict(row) for row in rows]
            from core.registration_sync import statuses as website_statuses
            website = website_statuses(self.database)
            for student in students:
                if website is not None:
                    student['_website_registration'] = website.get(student['id'], 'pending')
                student['_active_suspension'] = self.database.get_active_suspension(student['student_id'])
                if role == 'superadmin' and not student.get('is_archived'):
                    student['_lifecycle'] = self.database.get_student_archive_operation(
                        self.actor_token, student['student_id'])
            return students, role, total
        def loaded(result):
            if self._list_refresh_pending:
                self._list_refresh_pending = False
                self._reload_students()
                return
            students, role, total = result
            self._actor_role = role
            self._bin_total = total or 0
            if role in ('admin', 'superadmin'):
                self._enroll_btn.grid()
            else:
                self._enroll_btn.grid_remove()
            if role == 'superadmin':
                self._archive_view_btn.grid()
                self._delete_btn.pack(fill='x')
            else:
                self._archive_view_btn.grid_remove()
                self._delete_btn.pack_forget()
            self._students = students
            self._apply_filter()
        self._list_task.run(read, loaded, lambda error: self._set_status(f'Could not load students: {error}', error=True))

    def _apply_filter(self) -> None:
        selection = self._tree.selection()
        query = self._search_var.get().strip().lower()
        for item in self._tree.get_children():
            self._tree.delete(item)

        shown = 0
        for student in self._students:
            status_filter = self._status_filter.get()
            if status_filter != "All" and standing_label(student) != status_filter:
                continue
            name = (student.get("name") or "").lower()
            sid = (student.get("student_id") or "").lower()
            if query and not self._show_archived and query not in name and query not in sid:
                continue
            shown += 1
            active_suspension = student.get("_active_suspension")
            enrolled = student.get("enrolled_at") or ""
            if enrolled and "T" not in enrolled:
                enrolled = enrolled.replace(" ", " ")[:16]
            self._tree.insert(
                "", "end", iid=str(student["id"]),
                values=(
                    student.get("name", ""),
                    student.get("student_id", ""),
                    display_academics(student)["course"],
                    student.get("year_and_section", "") or "—",
                    student.get("gender", "") or "—",
                    standing_label(student),
                    suspension_label(active_suspension),
                    enrolled or "—",
                ),
            )

        label = "in Recycle Bin" if self._show_archived else "active students"
        total = self._bin_total if self._show_archived else len(self._students)
        self._count_label.configure(text=f"{shown} of {total} {label}")
        for widget in (self._bin_sort_menu, self._bin_page_label, self._bin_prev_btn, self._bin_next_btn):
            widget.grid() if self._show_archived else widget.grid_remove()
        if self._show_archived:
            pages = max(1, (total + self._bin_page_size - 1) // self._bin_page_size)
            self._bin_page_label.configure(text=f"Page {self._bin_page + 1} of {pages}")
            self._bin_prev_btn.configure(state='normal' if self._bin_page > 0 else 'disabled')
            self._bin_next_btn.configure(state='normal' if self._bin_page + 1 < pages else 'disabled')
            if total == 0:
                if not self._status_label.cget('text'):
                    self._set_status('The Recycle Bin is empty.' if not query else 'No Recycle Bin entries match this search.')
        if selection and self._tree.exists(selection[0]):
            self._tree.selection_set(selection[0])
        self._on_row_select()

    def _toggle_archived_view(self):
        if not self.actor_token or self._actor_role != 'superadmin':
            self._set_status("Only a current superadmin may open the Recycle Bin.", error=True)
            return
        self._show_archived = not self._show_archived
        self._archive_view_btn.configure(text="Show Active Students" if self._show_archived else "Recycle Bin")
        self._bin_page = 0
        self._selected_pk = None
        self._set_status('')
        self._reload_students()

    def _search_changed(self):
        if self._show_archived:
            self._bin_page = 0
            self._reload_students()
        else:
            self._apply_filter()

    def _sort_recycle_bin(self, value):
        self._bin_sort = {'Moved date': 'archived_at', 'Name': 'name', 'Student ID': 'student_id'}.get(value, 'archived_at')
        self._bin_page = 0
        self._reload_students()

    def _change_bin_page(self, delta):
        pages = max(1, (self._bin_total + self._bin_page_size - 1) // self._bin_page_size)
        self._bin_page = min(max(0, self._bin_page + delta), pages - 1)
        self._reload_students()

    def _on_row_select(self, _event: tk.Event | None = None) -> None:
        selection = self._tree.selection()
        previous_pk = self._selected_pk
        self._selected_pk = int(selection[0]) if selection else None
        if previous_pk != self._selected_pk and self._update_close is not None:
            self._update_close()
        student = self._resolve_selected_student()
        archived = bool(student and student.get("is_archived"))
        for button in (self._details_btn, self._update_btn):
            button.configure(state="normal" if student and not archived else "disabled")
        can_recycle = bool(student and not archived and self._actor_role == 'superadmin')
        self._delete_btn.configure(state="normal" if can_recycle else "disabled")
        if archived and self._actor_role == 'superadmin':
            self._purge_btn.pack(fill='x', pady=(6, 0))
            self._purge_btn.configure(state='normal' if not self._purge_task.busy else 'disabled')
        else:
            self._purge_btn.pack_forget()
            self._purge_btn.configure(state='disabled')
        if archived and self._actor_role == 'superadmin':
            self._restore_btn.pack(fill='x', pady=(6, 0))
            self._restore_btn.configure(state='normal')
        else:
            self._restore_btn.pack_forget()
            self._restore_btn.configure(state='disabled')
        self._suspensions_btn.configure(state="normal" if student and self.on_open_suspensions else "disabled")

        if student is None:
            self._clear_photo_label("No selection")
            self._selected_photo_label.configure(cursor="")
            self._photo_hint.configure(text="")
            self._summary_name.configure(text="Select a student")
            self._summary_identity.configure(text="Choose a row below to view details and actions.")
            self._summary_standing.configure(text="")
            self._summary_suspension.configure(text="")
            return

        if student.get("photo"):
            self._show_photo_bytes(student["photo"], self._selected_photo_label)
        else:
            self._clear_photo_label("No photo on file")
        self._selected_photo_label.configure(cursor="hand2")
        self._photo_hint.configure(text="Click to enlarge" if student.get("photo") else "")
        self._summary_name.configure(text=student.get("name") or "Unnamed student")
        display = dict(student, **display_academics(student))
        self._summary_identity.configure(text=" · ".join(
            str(display.get(key) or "—") for key in ("student_id", "college_department", "course", "year_and_section")))
        if archived:
            cloud_state = student.get('cloud_state', 'status unavailable')
            labels = {'pending': 'cloud revocation pending delivery', 'verified': 'cloud revocation verified',
                      'failed': 'Action failed — retry available'}
            detail = (f" · In Recycle Bin — {labels.get(cloud_state, cloud_state)}"
                      f" · Moved {student.get('lifecycle_at') or student.get('archived_at') or 'date unknown'}"
                      f" by {student.get('actor') or 'unknown'}"
                      f" · Reason: {student.get('reason') or 'not recorded'}")
            self._summary_identity.configure(text=self._summary_identity.cget('text') + detail)
        else:
            operation = student.get('_lifecycle') or {}
            if operation.get('operation_type') == 'restore':
                state = operation.get('state', 'pending')
                label = {'pending': 'Restored locally — cloud restoration pending delivery',
                         'verified': 'Restored — cloud restoration verified',
                         'failed': 'Action failed — retry available'} .get(state, 'Restored locally')
                self._summary_identity.configure(text=self._summary_identity.cget('text') +
                    f" · {label} · {operation.get('actor') or 'unknown'} · {operation.get('reason') or ''}")
        standing = standing_label(student)
        website_state = student.get('_website_registration')
        if website_state:
            website_label = {'registered': 'Website account ready',
                'existing_account': 'Existing website account — use its existing password',
                'pending': 'Website registration pending', 'not_published': 'Website account not published'}.get(website_state, 'Website registration pending')
            self._summary_identity.configure(text=self._summary_identity.cget('text') + ' · ' + website_label)
        self._summary_standing.configure(
            text=f"Status: {standing}",
            text_color=COLOR_SAFE if standing == "Enrolled" else COLOR_WARNING,
        )
        active = student.get("_active_suspension")
        self._summary_suspension.configure(
            text=suspension_label(active), text_color=COLOR_DANGER if active else COLOR_TEXT_MUTED)

    # ------------------------------------------------------------------
    # Image rendering (ImageTk — the render path that works here)
    # ------------------------------------------------------------------

    def _frame_to_photo(self, frame_bgr, max_w: int, max_h: int):
        try:
            rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
            pil = Image.fromarray(rgb)
            pil.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
            return ImageTk.PhotoImage(image=pil, master=self)
        except Exception:
            return None

    def _photo_bytes_to_photo(self, photo_blob: bytes, max_w: int, max_h: int):
        try:
            arr = np.frombuffer(photo_blob, dtype=np.uint8)
            frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if frame is None:
                return None
            return self._frame_to_photo(frame, max_w, max_h)
        except Exception:
            return None

    def _show_photo_bytes(self, photo_blob: bytes, label, max_w: int = 80, max_h: int = 80) -> None:
        photo = self._photo_bytes_to_photo(photo_blob, max_w, max_h)
        if photo is None:
            self._clear_photo_label("Could not load photo")
            return
        label.configure(image=photo, text="")
        label._cbvms_photo = photo  # prevent GC

    def _clear_photo_label(self, text: str) -> None:
        """Reliably clear the preview photo (tk.Label clears with image='')."""
        self._selected_photo_label.configure(image="", text=text)
        self._selected_photo_label._cbvms_photo = None

    def _resolve_selected_student(self) -> dict | None:
        if self._selected_pk is None:
            return None
        student = next((s for s in self._students if s["id"] == self._selected_pk), None)
        return student

    @staticmethod
    def _safe_grab(modal) -> None:
        try:
            if modal.winfo_exists():
                modal.grab_set()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Dashboard hooks (camera preview now lives in modals — no-ops)
    # ------------------------------------------------------------------

    def on_show(self, *, show_archived: bool | None = None) -> None:
        if show_archived is not None:
            # The backend revalidates the current staff session before bin reads.
            self._show_archived = show_archived
            self._archive_view_btn.configure(
                text="Show Active Students" if show_archived else "Recycle Bin")
            self._bin_page = 0
            self._selected_pk = None
            self._set_status('')
        # Always land on the student list when the panel is (re)opened.
        if self._enroll_screen is None:
            self._reload_students()
            self._list_screen.grid()

    def on_hide(self) -> None:
        # Navigating away mid-enroll: tear the flow down so its camera after()
        # loops stop and we return cleanly to the list for next time.
        if self._enroll_close is not None:
            self._enroll_close()
        if self._update_close is not None:
            self._update_close()

    def update_preview(self, frame: np.ndarray | None) -> None:
        return

    # ------------------------------------------------------------------
    # In-panel enroll flow (form → guided capture, no pop-up window)
    # ------------------------------------------------------------------

    def _open_enroll_flow(self) -> None:
        try:
            with self.database.connect() as conn:
                self.database._enrollment_staff(conn,self.username)
        except PermissionError as exc:
            self._set_status(str(exc),error=True)
            return
        """Take over the panel's center: show the details form first, then (once it is
        filled with valid info) swap to the guided face-capture wizard — no modal window."""
        if self.recognizer is None:
            self._set_status(
                "Face recognition not ready. Please wait for the model to load.", error=True,
            )
            return
        if self._enroll_screen is not None:
            return  # already in a flow

        self._list_screen.grid_remove()

        screen = ctk.CTkFrame(self, fg_color=COLOR_BG)
        screen.grid(row=0, column=0, sticky="nsew")
        screen.grid_columnconfigure(0, weight=1)
        screen.grid_rowconfigure(2, weight=1)
        self._enroll_screen = screen

        header = ctk.CTkFrame(screen, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=PADDING, pady=(0, 4))
        header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            header, text="Student Registration", font=heading_font(18), text_color=COLOR_TEXT,
        ).grid(row=0, column=0, sticky="w")
        self._build_enroll_stepper(header).grid(row=0, column=1, sticky="e")
        self._enrollment_terms, default_term = enrollment_term_options(self.database.get_academic_terms())
        self._enrollment_term_var=tk.StringVar(value=default_term)
        ctk.CTkOptionMenu(header,variable=self._enrollment_term_var,
            values=[REGISTER_WITHOUT_TERM,*self._enrollment_terms]).grid(row=1,column=0,pady=8)


        # Body host — the form and capture sub-steps swap in and out of this cell.
        body = ctk.CTkFrame(screen, fg_color="transparent")
        body.grid(row=2, column=0, sticky="nsew", pady=(8, 0))
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(0, weight=1)

        # Shared status line — persists across both sub-steps.
        self._enroll_status_label = ctk.CTkLabel(
            screen, text="", font=body_font(12), text_color=COLOR_TEXT_MUTED, wraplength=560,
        )
        self._enroll_status_label.grid(row=3, column=0, sticky="w", padx=PADDING, pady=(4, 0))

        state: dict = {
            "modal": self,  # wizard schedules after()/checks winfo_exists() against the panel
            "step": 0, "angle_frames": {}, "capturing": False, "alive": True, "body": body,
        }

        def _return_to_list() -> None:
            if state.get("capturing"):
                return
            state["alive"] = False
            if state.get("session"):
                state["session"].invalidate("Capture cancelled.")
            state["worker_busy"] = False
            for job_key in ("job_tick", "job_detect"):
                if state.get(job_key) is not None:
                    try:
                        self.after_cancel(state[job_key])
                    except Exception:
                        pass
                    state[job_key] = None
            self._enroll_status_label = None
            self._enroll_close = None
            self._enroll_screen = None
            self._enroll_step_chips = None
            try:
                screen.destroy()
            except Exception:
                pass
            self._list_screen.grid()

        state["close"] = _return_to_list
        self._enroll_close = _return_to_list

        self._build_enroll_form(body, state)

    # ------------------------------------------------------------------
    # Enroll progress stepper (① Details → ② Face Capture)
    # ------------------------------------------------------------------

    def _build_enroll_stepper(self, parent) -> ctk.CTkFrame:
        bar = ctk.CTkFrame(parent, fg_color="transparent")
        self._enroll_step_chips: list | None = []
        steps = [("1", "Details"), ("2", "Face Capture")]
        for i, (num, label) in enumerate(steps):
            chip = ctk.CTkFrame(bar, fg_color=COLOR_SURFACE, corner_radius=999,
                                border_width=1, border_color=COLOR_BORDER)
            chip.pack(side="left")
            dot = ctk.CTkLabel(chip, text=num, width=24, height=24, corner_radius=12,
                               fg_color=COLOR_BORDER, text_color=COLOR_TEXT_MUTED, font=body_font(12))
            dot.pack(side="left", padx=(6, 6), pady=4)
            txt = ctk.CTkLabel(chip, text=label, font=body_font(12), text_color=COLOR_TEXT_MUTED)
            txt.pack(side="left", padx=(0, 12), pady=4)
            self._enroll_step_chips.append((chip, dot, txt, num))
            if i < len(steps) - 1:
                ctk.CTkFrame(bar, fg_color=COLOR_BORDER, height=2, width=32).pack(side="left", padx=8)
        return bar

    def _set_enroll_step(self, idx: int) -> None:
        chips = getattr(self, "_enroll_step_chips", None)
        if not chips:
            return
        for i, (chip, dot, txt, num) in enumerate(chips):
            if i == idx:
                dot.configure(fg_color=COLOR_ACCENT, text_color=COLOR_TEXT, text=num)
                txt.configure(text_color=COLOR_TEXT)
                chip.configure(border_color=COLOR_ACCENT)
            elif i < idx:
                dot.configure(fg_color=COLOR_SAFE, text_color=COLOR_TEXT, text="✓")
                txt.configure(text_color=COLOR_TEXT_MUTED)
                chip.configure(border_color=COLOR_BORDER)
            else:
                dot.configure(fg_color=COLOR_BORDER, text_color=COLOR_TEXT_MUTED, text=num)
                txt.configure(text_color=COLOR_TEXT_MUTED)
                chip.configure(border_color=COLOR_BORDER)

    def _build_enroll_form(self, body, state: dict) -> None:
        """Sub-step 1 — details card (left) + guidance/tips panel (right), filling the width."""
        self._set_enroll_step(0)

        form_frame = ctk.CTkFrame(body, fg_color="transparent")
        form_frame.grid(row=0, column=0, sticky="nsew")
        form_frame.grid_columnconfigure(0, weight=3, uniform="enrollcols")
        form_frame.grid_columnconfigure(1, weight=2, uniform="enrollcols")
        form_frame.grid_rowconfigure(0, weight=1)
        state["form_frame"] = form_frame

        # LEFT — student details card
        card = CBVMSCard(form_frame)
        card.grid(row=0, column=0, sticky="nsew", padx=(0, PADDING))
        card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            card, text="Student Information", font=heading_font(16), text_color=COLOR_TEXT,
        ).grid(row=0, column=0, sticky="w", padx=PADDING_LG, pady=(PADDING_LG, 0))
        ctk.CTkLabel(
            card, text="Fill in the details, then continue to face capture.",
            font=body_font(12), text_color=COLOR_TEXT_MUTED,
        ).grid(row=1, column=0, sticky="w", padx=PADDING_LG, pady=(2, 14))

        card.grid_rowconfigure(2, weight=1)
        form = ScrollableFrame(card, fg_color="transparent", height=310)
        form.grid(row=2, column=0, sticky="nsew", padx=PADDING_LG, pady=(0, 4))
        form.grid_columnconfigure(1, weight=1)

        fields = [
            ("Full Name", "name"),
            ("Student ID", "student_id"),
            *CONTACT_FIELDS,
        ]
        self._entries = {}
        self._academics = AcademicFields(form)
        self._academics.grid(row=2, column=0, columnspan=2, sticky="ew")
        for r, (label, key) in enumerate(fields):
            if r >= 2:
                r += 1
            ctk.CTkLabel(form, text=label, font=body_font(13), text_color=COLOR_TEXT_MUTED).grid(
                row=r, column=0, sticky="w", pady=9, padx=(0, 16)
            )
            entry = ctk.CTkEntry(form, height=38)
            entry.grid(row=r, column=1, sticky="ew", pady=9)
            entry.bind("<Return>", lambda _e: self._enroll_continue(state))
            self._entries[key] = entry

        ctk.CTkLabel(form, text="Gender", font=body_font(13), text_color=COLOR_TEXT_MUTED).grid(
            row=len(fields) + 1, column=0, sticky="w", pady=9, padx=(0, 16)
        )
        self._gender_var = ctk.StringVar(value="Male")
        ctk.CTkSegmentedButton(
            form, values=["Male", "Female"], variable=self._gender_var, height=36,
        ).grid(row=len(fields) + 1, column=1, sticky="ew", pady=9)

        btns = ctk.CTkFrame(card, fg_color="transparent")
        btns.grid(row=3, column=0, sticky="ew", padx=PADDING_LG, pady=(14, PADDING_LG))
        ctk.CTkButton(
            btns, text="Cancel", width=130, height=40, corner_radius=CORNER_RADIUS,
            fg_color=COLOR_BORDER, hover_color=COLOR_DANGER, command=state["close"],
        ).pack(side="left")
        ctk.CTkButton(
            btns, text="Continue →", width=170, height=40, corner_radius=CORNER_RADIUS,
            font=heading_font(13), fg_color=COLOR_ACCENT, hover_color=COLOR_ACCENT_HOVER,
            command=lambda: self._enroll_continue(state),
        ).pack(side="right")

        # RIGHT — guidance / what happens next
        self._build_enroll_guidance(form_frame)

        self._entries["name"].focus_set()

    def _build_enroll_guidance(self, parent) -> None:
        """Static side panel that fills the right column and previews the capture step."""
        guide = CBVMSCard(parent)
        guide.grid(row=0, column=1, sticky="nsew")
        guide.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(guide, text="👤", font=heading_font(48), text_color=COLOR_ACCENT).grid(
            row=0, column=0, pady=(PADDING_LG, 2)
        )
        ctk.CTkLabel(
            guide, text="Next: Face Capture", font=heading_font(16), text_color=COLOR_TEXT,
        ).grid(row=1, column=0, padx=PADDING_LG)
        ctk.CTkLabel(
            guide,
            text="After you continue, we'll capture 3 quick angles of the student's face "
                 "(front, left, right) to build an accurate recognition profile.",
            font=body_font(12), text_color=COLOR_TEXT_MUTED, wraplength=240, justify="left",
        ).grid(row=2, column=0, padx=PADDING_LG, pady=(8, 16), sticky="w")

        tips = [
            ("💡", "Use even, front-facing lighting"),
            ("🙂", "Look straight at the camera"),
            ("🧢", "Remove hats, masks, or sunglasses"),
        ]
        tip_wrap = ctk.CTkFrame(guide, fg_color="transparent")
        tip_wrap.grid(row=3, column=0, padx=PADDING_LG, pady=(0, PADDING_LG), sticky="w")
        for icon, text in tips:
            trow = ctk.CTkFrame(tip_wrap, fg_color="transparent")
            trow.pack(anchor="w", pady=5)
            ctk.CTkLabel(trow, text=icon, font=body_font(15)).pack(side="left", padx=(0, 10))
            ctk.CTkLabel(
                trow, text=text, font=body_font(12), text_color=COLOR_TEXT_MUTED,
            ).pack(side="left")

    def _enroll_continue(self, state: dict) -> None:
        """Validate the form; on success, advance to the capture sub-step."""
        if not self._entries or self._gender_var is None:
            return
        name = self._entries["name"].get().strip()
        student_id = self._entries["student_id"].get().strip()
        email = self._entries["email"].get().strip()

        if not all([name, student_id]):
            self._set_enroll_status("Name and student ID are required. Contacts are optional.", error=True)
            return
        if email and not _EMAIL_RE.match(email):
            self._set_enroll_status(
                "Please enter a valid email address (or leave it blank).", error=True)
            return
        try:
            self._academics.values()
            validate_contacts({key: self._entries[key].get() for _, key in CONTACT_FIELDS})
        except ValueError as exc:
            self._set_enroll_status(str(exc), error=True)
            return
        self._set_enroll_status('Checking student ID…')
        if 'details_task' not in state:
            state['details_task'] = BackgroundTask(state['form_frame'])
        snapshot = (student_id, self._academics.raw())
        def checked(exists):
            if (snapshot !=
                    (self._entries['student_id'].get().strip(), self._academics.raw())):
                self._set_enroll_status('Details changed. Continue again.', error=True)
                return
            self._set_enroll_status('')
            self._build_enroll_capture(state)
        state['details_task'].run(lambda: self.database.student_id_exists(student_id), checked,
            lambda message: self._set_enroll_status(message, error=True))

    def _build_enroll_capture(self, state: dict) -> None:
        """Sub-step 2 — guided multi-angle capture. The form is hidden (not destroyed) so
        _finish_enroll can still read self._entries / self._gender_var, and Back can restore it."""
        form_frame = state.get("form_frame")
        if form_frame is not None:
            form_frame.grid_remove()
        self._set_enroll_step(1)

        cap_frame = ctk.CTkFrame(state["body"], fg_color="transparent")
        cap_frame.grid(row=0, column=0, sticky="nsew")
        cap_frame.grid_columnconfigure(0, weight=1)
        cap_frame.grid_rowconfigure(1, weight=1)
        state["capture_frame"] = cap_frame

        ctk.CTkButton(
            cap_frame, text="← Back to details", width=150, height=28,
            corner_radius=CORNER_RADIUS, fg_color="transparent", hover_color=COLOR_BORDER,
            text_color=COLOR_TEXT_MUTED, font=body_font(11),
            command=lambda: self._enroll_back_to_form(state),
        ).grid(row=0, column=0, sticky="w", padx=4, pady=(0, 4))

        cam_card = CBVMSCard(cap_frame)
        cam_card.grid(row=1, column=0)  # centered

        # Fresh capture pass each time we enter this sub-step. The enroll capture uses a
        # large preview (big=True) to fill the panel; the Update-Photo modal keeps defaults.
        state["alive"] = True
        state["step"] = 0
        state["angle_frames"] = {}
        self._build_capture_wizard(
            cam_card, state, on_finish=self._finish_enroll, finish_text=_ENROLL_FINISH_TEXT,
            preview_size=(520, 390), big=True,
        )

    def _enroll_back_to_form(self, state: dict) -> None:
        """Return to the details form (values preserved), stopping the live camera loops."""
        if state.get("capturing"):
            return
        state["alive"] = False
        if state.get("session"):
            state["session"].invalidate("Capture cancelled.")
        state["worker_busy"] = False
        for job_key in ("job_tick", "job_detect"):
            if state.get(job_key) is not None:
                try:
                    self.after_cancel(state[job_key])
                except Exception:
                    pass
                state[job_key] = None
        cap_frame = state.get("capture_frame")
        if cap_frame is not None:
            try:
                cap_frame.destroy()
            except Exception:
                pass
            state["capture_frame"] = None
        self._set_enroll_step(0)
        form_frame = state.get("form_frame")
        if form_frame is not None:
            form_frame.grid()
        self._set_enroll_status("")

    def _clear_form(self) -> None:
        for entry in self._entries.values():
            try:
                entry.delete(0, "end")
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Guided multi-angle capture wizard (shared by enroll + update)
    # ------------------------------------------------------------------

    def _build_capture_wizard(
        self, card, state: dict, *, on_finish, finish_text: str,
        preview_size: tuple[int, int] = (PREVIEW_WIDTH, PREVIEW_HEIGHT), big: bool = False,
    ) -> None:
        """Build the 3-step front/left/right capture UI into `card`.

        `state` carries: modal, step, angle_frames, capturing, alive, widget refs.
        `on_finish(modal, state)` runs once all angles are captured/skipped.
        `preview_size`/`big` scale the preview + controls (enroll uses a big preview; the
        Update-Photo modal keeps the compact default).
        """
        pw, ph = preview_size
        state["preview_w"], state["preview_h"] = pw, ph
        state["mirror"] = MirrorController()
        state["student_key"] = self._capture_student_key(state)
        state["session"] = CaptureSession(state["student_key"])
        state["results"] = queue.Queue(maxsize=1)
        state["worker_busy"] = False
        state["reviewing"] = False
        state["capturing"] = False
        state["on_finish"] = on_finish
        state["finish_text"] = finish_text
        self._init_wizard_preview(state)
        def disposed(event):
            if event.widget is card:
                state['alive'] = False
                state['worker_busy'] = state['capturing'] = False
                state['session'].invalidate('Capture closed.')
        card.bind('<Destroy>',disposed,add='+')
        pad = 16 if big else 12
        csz = 38 if big else 30

        # Warm up inference without blocking the UI thread.
        if self.recognizer is not None:
            threading.Thread(target=self.recognizer._ensure_models, daemon=True).start()

        # Step indicator (3 circles + caption)
        ind = ctk.CTkFrame(card, fg_color="transparent")
        ind.pack(fill="x", padx=pad, pady=(pad, 2))
        crow = ctk.CTkFrame(ind, fg_color="transparent")
        crow.pack()
        circles = []
        for i in range(3):
            c = ctk.CTkLabel(crow, text=str(i + 1), width=csz, height=csz, corner_radius=csz // 2,
                             fg_color=COLOR_BORDER, text_color=COLOR_TEXT_MUTED,
                             font=body_font(15 if big else 13))
            c.pack(side="left", padx=8 if big else 6)
            circles.append(c)
        step_caption = ctk.CTkLabel(ind, text="", font=body_font(14 if big else 12),
                                    text_color=COLOR_TEXT)
        step_caption.pack(pady=(8 if big else 6, 0))
        if "target_pk" in state:
            identity = state["target_student_id"]
        else:
            identity = f"{self._entries['name'].get().strip()} · {self._entries['student_id'].get().strip()}"
        state["identity"] = identity
        ctk.CTkLabel(ind, text="Turn toward your own left/right; mirroring only changes the preview.\n"
            "Head angle is guided, not measured. Confirm each pose in review.",
            font=body_font(11), wraplength=pw-20).pack(pady=4)
        state["circles"] = circles
        state["step_caption"] = step_caption

        # Live preview canvas (pose-guide overlay drawn each tick) with an overlaid mirror toggle.
        cam_wrap = ctk.CTkFrame(card, fg_color="transparent")
        cam_wrap.pack(padx=pad, pady=(8, 6))
        canvas = tk.Canvas(cam_wrap, width=pw, height=ph,
                           bg=COLOR_BG, highlightthickness=0, borderwidth=0)
        canvas.pack()
        mirror_btn = make_mirror_button(cam_wrap, state["mirror"])
        mirror_btn.place(in_=canvas, relx=1.0, x=-8, y=8, anchor="ne")
        mirror_btn.lift()
        state["canvas"] = canvas
        state["canvas_item"] = None
        state["img"] = None

        # Detection status (dot + text)
        srow = ctk.CTkFrame(card, fg_color="transparent")
        srow.pack(pady=(0, 6))
        dot = ctk.CTkLabel(srow, text="●", font=body_font(16 if big else 14),
                           text_color=COLOR_TEXT_MUTED)
        dot.pack(side="left", padx=(0, 6))
        det_status = ctk.CTkLabel(srow, text="Loading model…", font=body_font(13 if big else 12),
                                  text_color=COLOR_TEXT_MUTED)
        det_status.pack(side="left")
        state["dot"] = dot
        state["det_status"] = det_status

        # Capture + skip
        cap_btn = ctk.CTkButton(
            card, text="Capture This Angle", height=46 if big else 40, corner_radius=CORNER_RADIUS,
            font=heading_font(14) if big else None,
            fg_color=COLOR_ACCENT, hover_color=COLOR_ACCENT_HOVER,
            command=lambda: self._wizard_capture(state, on_finish, finish_text),
        )
        cap_btn.pack(fill="x", padx=pad, pady=(2, 4))
        state["cap_btn"] = cap_btn
        skip_btn = ctk.CTkButton(
            card, text="Skip this angle →", height=26 if big else 24, corner_radius=CORNER_RADIUS,
            fg_color="transparent", hover_color=COLOR_BORDER, text_color=COLOR_TEXT_MUTED,
            font=body_font(12 if big else 11),
            command=lambda: self._wizard_skip(state, on_finish, finish_text),
        )
        skip_btn.pack(padx=pad, pady=(0, 6))
        state["skip_btn"] = skip_btn

        # Progress pills
        prow = ctk.CTkFrame(card, fg_color="transparent")
        prow.pack(pady=(0, pad))
        pills = {}
        for key, _instr in _ANGLES:
            p = ctk.CTkLabel(prow, text=f"{key.title()}: 0", font=body_font(12 if big else 11),
                             text_color=COLOR_TEXT_MUTED, fg_color=COLOR_BG,
                             corner_radius=999, padx=10 if big else 8, pady=3 if big else 2)
            p.pack(side="left", padx=5 if big else 4)
            pills[key] = p
        state["pills"] = pills

        reviews = state['review_controls'] = ctk.CTkFrame(card,fg_color='transparent')
        def review(delta):
            captures = self._ordered_captures(state)
            if state['reviewing'] and captures:
                state['review_index'] = (state.get('review_index',0)+delta) % len(captures)
                self._show_frozen(state,captures[state['review_index']])
                angles = [key for key,_ in _ANGLES if state['angle_frames'].get(key)]
                state['step_caption'].configure(text=f"Review {angles[state['review_index']]} — {state['identity']}")
        ctk.CTkButton(reviews,text='← Previous capture',command=lambda:review(-1)).pack(side='left')
        ctk.CTkButton(reviews,text='Next capture →',command=lambda:review(1)).pack(side='right')
        self._wizard_refresh(state, finish_text)
        self._wizard_tick(state)

    def _capture_student_key(self, state):
        if "target_pk" in state:
            return ("update", self._selected_pk, state["target_student_id"])
        return ("enroll", self._enrollment_term_var.get(), tuple((key, entry.get().strip())
                               for key, entry in self._entries.items()), self._academics.raw(), self._gender_var.get())

    def _capture_current(self, state):
        return (state.get("alive", False) and state["modal"].winfo_exists()
                and state["student_key"] == self._capture_student_key(state))

    @staticmethod
    def _draw_pose_guide(disp, step: int, mirror: bool = False):
        cx, cy, rx, ry = guide_geometry(disp.shape, step)
        if mirror:
            cx = disp.shape[1] - cx
        cv2.ellipse(disp, (round(cx), round(cy)), (round(rx), round(ry)),
                    0, 0, 360, (255, 255, 255), 2)
        return disp

    def _render_capture(self, state, frame, box=None, *, frozen=False):
        pw, ph = state["preview_w"], state["preview_h"]
        if frozen:
            # The saved JPEG stays unmirrored; only its display copy is fitted.
            h, w = frame.shape[:2]
            scale = min(pw / w, ph / h)
            fitted = cv2.resize(frame, (max(1, round(w*scale)), max(1, round(h*scale))))
            disp = np.zeros((ph, pw, 3), dtype=np.uint8)
            fh, fw = fitted.shape[:2]
            x, y = (pw-fw)//2, (ph-fh)//2
            disp[y:y+fh, x:x+fw] = fitted
        else:
            # Resize once, then draw at preview resolution. Detection/capture retain
            # the untouched full-resolution sample and raw-coordinate face box.
            disp = cv2.resize(frame, (pw, ph))
            self._draw_pose_guide(disp, state["step"])
            if box is not None:
                h, w = frame.shape[:2]
                x1, y1, x2, y2 = (np.asarray(box)*np.array([pw/w, ph/h]*2)).astype(int)
                cv2.rectangle(disp, (x1, y1), (x2, y2), (90, 220, 40), 2)
            if state["mirror"].display_mirror():
                disp = cv2.flip(disp, 1)
        rgb = cv2.cvtColor(disp, cv2.COLOR_BGR2RGB)
        photo = ImageTk.PhotoImage(image=Image.fromarray(rgb), master=state["canvas"])
        state["img"] = photo
        if state["canvas_item"] is None:
            state["canvas_item"] = state["canvas"].create_image(0, 0, anchor=tk.NW, image=photo)
        else:
            state["canvas"].itemconfig(state["canvas_item"], image=photo)

    def _show_frozen(self, state, capture):
        # Decode the exact JPEG bytes that persistence receives, unmirrored.
        crop = cv2.imdecode(np.frombuffer(capture.photo, np.uint8), cv2.IMREAD_COLOR)
        self._render_capture(state, crop, frozen=True)

    @staticmethod
    def _init_wizard_preview(state):
        state.update(preview_tracker=FacePreviewTracker(), preview_session=None,
                     last_rendered=None, next_validation=0.0, preview_feedback=None,
                     preview_metrics=PreviewMetrics(), source_times=deque(maxlen=300),
                     last_source_sample=None, next_diagnostics=time.monotonic()+5,
                     wizard_id=uuid.uuid4().hex, next_capture_diagnostic=0., inflight=None)

    def _start_wizard_validation(self, state, session, sample):
        # No executor backlog: acquire once, then copy the exact most recent sample.
        # A cancelled native inference owns its lock until it actually returns.
        if not self._capture_inference_lock.acquire(blocking=False):
            return
        state['worker_busy'] = True
        started = time.monotonic()
        state['validation_started_at'] = started
        state['next_validation'] = started + VALIDATION_INTERVAL
        token = state['inflight'] = object()
        request_id = session.request_id
        results, recognizer = state['results'], self.recognizer
        # CameraSample's consumer owns a copy, but also protect custom sample providers.
        from dataclasses import replace
        try:
            frame = sample.frame.copy()
            frame.setflags(write=False)
            frozen_sample = replace(sample, frame=frame)
        except Exception as exc:
            state['worker_busy'] = False
            state['inflight'] = None
            self._capture_inference_lock.release()
            session.invalidate(f'Camera sample unavailable: {exc}. Try again.')
            return

        def detect():
            faces, error = [], None
            try:
                if state.get('alive') and state['session'] is session and session.request_id == request_id:
                    if recognizer is None:
                        raise RuntimeError('Face recognition is not available')
                    faces = recognizer.enrollment_faces(frozen_sample.frame)
            except Exception as exc:
                error = str(exc)
            finally:
                result = CaptureValidation(session, frozen_sample, faces, error,
                                           request_id, max(0,time.monotonic()-started))
                try:
                    results.put_nowait(result)
                except queue.Full:
                    try:
                        results.get_nowait()
                    except queue.Empty:
                        pass
                    results.put_nowait(result)
                if state.get('inflight') is token:
                    state['worker_busy'] = False
                    state['inflight'] = None
                self._capture_inference_lock.release()

        try:
            # Retire destroyed Tk widget/font cycles on their owning thread.
            # Otherwise thread startup can trigger a font finalizer on the new
            # worker while Tk is waiting for Thread.start(), deadlocking both.
            gc.collect()
            threading.Thread(target=detect, daemon=True, name='enrollment-validation').start()
        except Exception as exc:
            state['worker_busy'] = False
            state['inflight'] = None
            self._capture_inference_lock.release()
            session.invalidate(f'Face validation could not start: {exc}. Try again.')

    @staticmethod
    def _wizard_feedback(state, session):
        frozen = session.frozen is not None
        message = ("Frozen face preview — confirm or retake" if frozen else
                   "Validating capture… Hold still." if session.pending else session.message)
        ready = frozen or session.ready and not session.pending
        color = COLOR_SAFE if ready else COLOR_DANGER
        value = (message, color, "Use This Capture" if frozen else "Capture This Angle",
                 "normal" if ready else "disabled", "Retake" if frozen else "Skip this angle →",
                 "disabled" if session.pending else "normal")
        previous = state.get("preview_feedback")
        if previous is None or previous[:2] != value[:2]:
            state["det_status"].configure(text=message, text_color=color)
            state["dot"].configure(text_color=color)
        if previous is None or previous[2:4] != value[2:4]:
            state["cap_btn"].configure(text=value[2], state=value[3])
        if previous is None or previous[4:] != value[4:]:
            state["skip_btn"].configure(text=value[4], state=value[5])
        state["preview_feedback"] = value

    def _wizard_tick(self, state: dict) -> None:
        if not state.get("alive") or not state["modal"].winfo_exists():
            state["session"].invalidate("Capture closed.")
            state["worker_busy"] = False
            return
        started = time.monotonic()
        session = state["session"]
        tracker = state["preview_tracker"]
        if not self._capture_current(state):
            session.invalidate("Student changed. Close this capture and select the student again.")
            state["angle_frames"] = {}
            tracker.clear()
            state["canvas"].delete("all")
            state["canvas_item"] = None
            state["img"] = None
            state["cap_btn"].configure(state="disabled")
            state["skip_btn"].configure(state="disabled")
            state["det_status"].configure(text=session.message, text_color=COLOR_DANGER)
            return
        if state["preview_session"] is not session:
            tracker.clear()
            state["preview_session"] = session
            state["last_rendered"] = None
            state["next_validation"] = 0.0
            state["preview_feedback"] = None
            # A deliberate frozen-review pause is not a slow live-preview frame.
            state["preview_metrics"] = PreviewMetrics()
            state["source_times"].clear()
            state["last_source_sample"] = None
            state["next_diagnostics"] = started + 5
        if not state["reviewing"] and session.frozen is None:
            try:
                sample = self.get_frame_sample() if self.get_frame_sample else None
            except Exception:
                sample = None
            now = time.monotonic()
            fresh = sample is not None and 0 <= now-sample.captured_at <= MAX_FRAME_AGE
            if not fresh:
                session.invalidate(STALE_MESSAGE)
                tracker.clear()
                if state["last_rendered"] is not None:
                    state["canvas"].delete("all")
                    state["canvas_item"] = None
                    state["img"] = None
                    state["last_rendered"] = None
            elif session.last_sample and sample.frame_id[0] != session.last_sample.frame_id[0]:
                session.invalidate("Camera changed. Hold still and capture again.")
                tracker.clear()
            if fresh and sample.frame_id != state["last_source_sample"]:
                state["source_times"].append(sample.captured_at)
                state["last_source_sample"] = sample.frame_id
            session.expire(now)
            # Loss of an established flow track is a reason to reject an in-flight
            # capture. Failure to initialize flow is NOT evidence of target loss.
            tracked_before = tracker.sample is not None
            try:
                preview_box = tracker.advance(sample, state['step']) if fresh else None
            except cv2.error:
                tracker.fail('flow_error')
                preview_box = None
            if session.pending and fresh and tracked_before and preview_box is None:
                session.invalidate('Target tracking lost. Reacquiring face; capture again when Ready.')
            if state.get('worker_busy') and now-state.get('validation_started_at',now) >= CAPTURE_TIMEOUT:
                session.invalidate('Face detector is busy. Retry when Ready, or restart the app if it does not recover.')
            try:
                result = state["results"].get_nowait()
                owner, detected_sample, faces, error = result
                state["last_face_count"] = len(faces)
                state["worker_busy"] = False
                state["preview_metrics"].inference_seconds.append(
                    getattr(result,"duration",max(0, now-state.get("validation_started_at", now))))
                if (owner is session and fresh and sample.frame_id[0] == detected_sample.frame_id[0]
                        and getattr(result,"request_id",session.request_id) == session.request_id):
                    # Never freeze an in-flight frame acquired before the user's click.
                    if not session.pending or detected_sample.captured_at > state.get("requested_at", 0):
                        if error:
                            session.invalidate(f'Face detection unavailable: {error}. Please try again.')
                            face = None
                        elif not 0 <= now-detected_sample.captured_at <= MAX_FRAME_AGE:
                            session.invalidate('Face validation took too long. Wait for fresh validation and retry.')
                            face = None
                        else:
                            face = session.observe(detected_sample, faces, state['step'], now)
                        if face is None:
                            tracker.clear()
                        else:
                            try:
                                tracker.reset(detected_sample, face[0])
                            except cv2.error:
                                tracker.fail('initialization_error')
                        if session.frozen is not None:
                            captures = self._ordered_captures(state)
                            if captures and float(captures[0].embedding @ session.frozen.embedding) < .55:
                                session.frozen = None
                                session.invalidate("Target changed. Retake with the same person.")
                                tracker.clear()
                            else:
                                self._show_frozen(state, session.frozen)
            except queue.Empty:
                pass
            if session.frozen is None:
                # Only optical flow runs between validations; its box is display-only.
                # Full validation of a fresh frame still determines every saved pixel.
                try:
                    box = tracker.advance(sample, state['step']) if fresh else None
                except cv2.error:
                    tracker.fail('flow_error')
                    box = None
                if session.previous is not None and box is None and not session.pending:
                    session.message = ('Ready — face validated; preview guide reacquiring.' if session.ready else
                                       'Reacquiring face — hold still inside the guide.')
                    # Keep the four-per-second cap; the next validation uses latest pixels.
                    state['next_validation'] = min(state['next_validation'],
                        state.get('validation_started_at',now) + VALIDATION_INTERVAL)
                if session.previous is not None and session.last_sample and not session.pending and now-session.last_sample.captured_at > MAX_FRAME_AGE:
                    session.invalidate("Face validation is stale. Reacquiring face…")
                    tracker.clear()
                    box = None
                orientation = state["mirror"].display_mirror()
                render_key = (sample.frame_id, orientation) if fresh else None
                if fresh and render_key != state["last_rendered"]:
                    self._render_capture(state, sample.frame, box)
                    state["last_rendered"] = render_key
                    state["preview_metrics"].rendered(sample, time.monotonic())
                if (fresh and not state["worker_busy"] and now >= state["next_validation"] and
                        (session.last_sample is None or sample.frame_id != session.last_sample.frame_id)):
                    self._start_wizard_validation(state, session, sample)
            self._wizard_feedback(state, session)
            # At most two records per second per wizard, no images/embeddings/names.
            if now >= state.get('next_capture_diagnostic',0):
                state['next_capture_diagnostic'] = now + .5
                event('enrollment_capture_state', wizard=state.get('wizard_id'), step=state['step'],
                      frame_id=sample.frame_id if sample else None,
                      frame_age=round(now-sample.captured_at,3) if sample else None,
                      validated_frame=session.last_sample.frame_id if session.last_sample else None,
                      inference_seconds=state['preview_metrics'].inference_seconds[-1] if state['preview_metrics'].inference_seconds else None,
                      phase=session.phase, ready=session.ready, pending=session.pending,
                      detected_faces=state.get('last_face_count'), selected=session.previous is not None,
                      reason=session.message, tracking_failure=getattr(tracker,'failure_reason',''),
                      worker_busy=state.get('worker_busy'), lock_busy=self._capture_inference_lock.locked())
        if os.environ.get("CBVMS_CAMERA_DIAGNOSTICS") == "1" and started >= state["next_diagnostics"]:
            metrics = state["preview_metrics"].summary(state["source_times"])
            # These source samples are those observed by this consumer, not all reads.
            metrics["observed_source_fps"] = metrics.pop("source_fps")
            metrics["phase"] = "review" if state["reviewing"] or session.frozen else "live"
            print(f"[Enrollment preview] {metrics}")
            state["next_diagnostics"] = started + 5
        elapsed_ms = round((time.monotonic()-started)*1000)
        state["job_tick"] = state["modal"].after(
            max(1, PREVIEW_INTERVAL_MS-elapsed_ms), lambda: self._wizard_tick(state))

    @staticmethod
    def _ordered_captures(state):
        return [c for key, _ in _ANGLES for c in state["angle_frames"].get(key, [])]

    def _update_pills(self, state: dict) -> None:
        for key, pill in state["pills"].items():
            n = len(state["angle_frames"].get(key, []))
            pill.configure(text=f"{key.title()}: {'✓' if n else '0'}",
                           text_color=COLOR_SAFE if n else COLOR_TEXT_MUTED)

    def _wizard_refresh(self, state: dict, finish_text: str) -> None:
        state["preview_feedback"] = None
        step = state["step"]
        for i, circle in enumerate(state["circles"]):
            circle.configure(text="✓" if i < step else str(i+1),
                             fg_color=COLOR_SAFE if i < step else COLOR_ACCENT if i == step else COLOR_BORDER)
        state["step_caption"].configure(text=f"Step {step+1} of 3 — {_ANGLES[step][1]}")
        state["cap_btn"].configure(text="Capture This Angle", state="disabled")
        state["skip_btn"].configure(text="Skip this angle →", state="normal")
        self._update_pills(state)

    def _wizard_capture(self, state: dict, on_finish, finish_text: str) -> None:
        if not self._capture_current(state) or state.get("capturing"):
            return
        if state["reviewing"]:
            on_finish(state["modal"], state)
            return
        session = state["session"]
        if session.frozen is not None:
            state["angle_frames"][_ANGLES[state["step"]][0]] = [session.frozen]
            self._wizard_next(state, on_finish, finish_text)
        elif session.request(time.monotonic()):
            state["requested_at"] = session.requested_at
            self._wizard_feedback(state, session)
            state["next_validation"] = 0.0
            state["preview_feedback"] = None
            state["cap_btn"].configure(state="disabled")
            state["skip_btn"].configure(state="disabled")

    def _wizard_retake(self, state):
        if state.get("capturing") or not self._capture_current(state):
            return
        if state["reviewing"]:
            state["angle_frames"] = {}
            state["step"] = 0
        state["reviewing"] = False
        if "review_controls" in state:
            state["review_controls"].pack_forget()
        state["session"] = CaptureSession(state["student_key"])
        confirmed = self._ordered_captures(state)
        if confirmed:
            state['session'].anchor = confirmed[0].embedding
        state["canvas"].delete("all")
        state["canvas_item"] = None
        state["img"] = None
        self._wizard_refresh(state, state["finish_text"])

    def _wizard_skip(self, state: dict, on_finish, finish_text: str) -> None:
        if not self._capture_current(state) or state.get("capturing") or state["session"].pending:
            return
        if state["reviewing"] or state["session"].frozen is not None:
            self._wizard_retake(state)
            return
        if state["step"] == 2 and not self._ordered_captures(state):
            state["det_status"].configure(text="Capture at least one angle before finishing.", text_color=COLOR_DANGER)
            return
        self._wizard_next(state, on_finish, finish_text)

    def _wizard_next(self, state: dict, on_finish, finish_text: str) -> None:
        anchor = state["session"].anchor
        state["step"] += 1
        state["session"] = CaptureSession(state["student_key"])
        state["session"].anchor = anchor
        confirmed = self._ordered_captures(state)
        if confirmed:
            state['session'].anchor = confirmed[0].embedding
        if state["step"] >= len(_ANGLES):
            state["reviewing"] = True
            self._show_frozen(state, self._ordered_captures(state)[0])
            state["step_caption"].configure(text=f"Review — {state['identity']}")
            state['review_index'] = 0
            state["det_status"].configure(text="Review every confirmed capture using the arrows. These images supply the saved embeddings.", text_color=COLOR_SAFE)
            if 'review_controls' in state:
                state['review_controls'].pack(fill='x', padx=12, pady=4)
            state["cap_btn"].configure(text="Save", state="normal")
            state["skip_btn"].configure(text="Retake", state="normal")
            self._update_pills(state)
            return
        self._wizard_refresh(state, finish_text)

    def _capture_save_payload(self, state):
        if not self._capture_current(state) or not state.get("reviewing") or state.get("capturing") or state.get("saved"):
            raise ValueError("Capture changed. Review the selected student's face again.")
        return capture_payload(self._ordered_captures(state), state["student_key"])

    def _save_capture_async(self, state, operation, completed):
        """Keep SQLite/gallery/email latency off Tk, and deliver on Tk's own timer."""
        state['capturing'] = True
        state['cap_btn'].configure(text='Saving…',state='disabled')
        state['skip_btn'].configure(state='disabled')
        results = queue.Queue(maxsize=1)
        def work():
            try:
                results.put((operation(),None))
            except Exception as exc:
                results.put((None,str(exc)))
        def deliver():
            if not state.get('alive') or not state['modal'].winfo_exists():
                state['capturing'] = False
                return
            try:
                result,error = results.get_nowait()
            except queue.Empty:
                state['job_save'] = state['modal'].after(50,deliver)
                return
            state['capturing'] = False
            if error:
                state['det_status'].configure(text=f'Save failed: {error}. Your captures are preserved; retry.',text_color=COLOR_DANGER)
                state['cap_btn'].configure(text='Save',state='normal')
                state['skip_btn'].configure(state='normal')
            else:
                state['saved'] = True
                completed(result)
        try:
            threading.Thread(target=work,daemon=True,name='enrollment-save').start()
        except Exception as exc:
            results.put((None,str(exc)))
        deliver()

    def _finish_enroll(self, modal, state: dict) -> None:
        try:
            blob,photo = self._capture_save_payload(state)
            values = {key:entry.get().strip() for key,entry in self._entries.items()}
            values.update(self._academics.values())
            if not all(values.get(k) for k in ('name','student_id')):
                raise ValueError('Name and student ID are required.')
            selection = self._enrollment_term_var.get()
            term_id = self._enrollment_terms.get(selection)
            if selection != REGISTER_WITHOUT_TERM and not term_id:
                raise ValueError('Select registration without a term, or a published current or upcoming term.')
            captures = tuple(self._ordered_captures(state))
            student_key = state['student_key']
            with self.database.connect() as conn:
                self.database._enrollment_staff(conn,self.username)
            contacts = {key:values.get(key,'') for _,key in CONTACT_FIELDS}
            validate_contacts(dict(contacts,email=values.get('email','')))
        except ValueError as exc:
            state['det_status'].configure(text=str(exc),text_color=COLOR_DANGER)
            return
        import secrets
        import string
        password = ''.join(secrets.choice(string.ascii_letters+string.digits) for _ in range(10))
        gender = self._gender_var.get()
        sid = values['student_id']
        database,recognizer = self.database,self.recognizer
        def save():
            existing=database.get_student_by_student_id(sid)
            new_student=None
            if existing is None:
                new_student=dict(student_id=sid,name=values['name'],course=values['course'],
                    year_and_section=values['year_and_section'],gender=gender,encoding=None,photo=None,
                    college_department=values['college_department'],report_year_level=values['report_year_level'],
                    report_section=values['report_section'],email=values.get('email',''),contacts=contacts,
                    account_password=password)
            if term_id is None:
                if new_student is None:
                    raise ValueError('Student already registered. Select a published term to confirm enrollment, or edit the existing student.')
                database.register_student_with_capture(new_student,captures,student_key,actor=self.username)
            else:
                database.confirm_term_enrollment(sid,term_id,values,captures,student_key,actor=self.username,new_student=new_student)
            note = ''
            from core.cloud_sync import CONFIG
            if not CONFIG.exists():
                note = ' Website sync is not configured on this computer; this save does not update website login.'
            try:
                recognizer.load_known_faces()
            except Exception:
                note += ' Saved; reopen the monitor to reload recognition.'
            username = None
            try:
                with database.connect() as conn:
                    username = conn.execute('SELECT username FROM student_accounts WHERE student_id=?',(sid,)).fetchone()[0]
            except Exception:
                note += ' Account saved; check Account Manager for the username.'
            return note,username,existing is None
        def completed(result):
            note,username,is_new = result
            self._clear_form()
            self._reload_students()
            outcome = 'Student registered. Academic term not assigned yet.' if term_id is None else 'Term enrollment confirmed.'
            self._set_status(f'{outcome} Login: {username or "See Account Manager"}. '+(f'Temporary password: {password}. ' if is_new else 'Existing credentials preserved. ')+note,success=True)
            if state.get('close'):
                state['close']()
            # Existing optional delivery never determines whether registration committed.
            if is_new and values.get('email') and username:
                def email():
                    from core.email_sender import send_credentials
                    from core.registration_sync import email_note
                    send_credentials(to_email=values['email'],student_name=values['name'],
                                     student_id=sid,username=username,password=password,
                                     website_note=email_note(database, sid))
                threading.Thread(target=email,daemon=True,name='enrollment-credentials').start()
        self._save_capture_async(state,save,completed)

    def _finish_update(self, modal, state: dict) -> None:
        try:
            blob,photo = self._capture_save_payload(state)
        except ValueError as exc:
            state['det_status'].configure(text=str(exc),text_color=COLOR_DANGER)
            return
        pk,sid = state['target_pk'],state['target_student_id']
        database,recognizer = self.database,self.recognizer
        def save():
            row = database.get_student(pk)
            if row is None or row['student_id'] != sid:
                raise ValueError('Student record changed. Reopen capture for the correct student.')
            if not database.update_student_encoding(pk,blob,photo,expected_student_id=sid):
                raise ValueError('Student record changed. Reopen Update Photo for the correct student.')
            note = ''
            try:
                recognizer.load_known_faces()
            except Exception:
                note = ' Reopen the monitor to reload recognition.'
            return note
        def completed(note):
            self._reload_students()
            self._set_status('Photo updated successfully.'+note,success=True)
            if state.get('close'):
                state['close']()
        self._save_capture_async(state,save,completed)

    # ------------------------------------------------------------------
    # Delete
    # ------------------------------------------------------------------

    def _delete_selected(self) -> None:
        if self._selected_pk is None:
            self._set_status("Select a student to move to the Recycle Bin.", error=True)
            return
        student = next((s for s in self._students if s["id"] == self._selected_pk), None)
        if not student:
            self._set_status("The selected student is no longer in this list. Refresh and try again.", error=True)
            return
        if not self.actor_token or self._actor_role != 'superadmin':
            self._set_status("Only a current superadmin may move students to the Recycle Bin.", error=True)
            return
        if self._delete_task.busy:
            return
        pk, sid = int(student["id"]), str(student["student_id"])
        version = int(student.get("archive_version", 0))
        name = student.get("name") or sid
        reason = simpledialog.askstring('Recycle Student', 'Reason for moving this student to the Recycle Bin:',
                                        parent=self.winfo_toplevel())
        if reason is None:
            return
        reason = reason.strip()
        if not reason:
            self._set_status('A reason is required.', error=True)
            return
        if not messagebox.askyesno(
            "Move Student to Recycle Bin",
            f"Move {name} out of active management? Local account access will be blocked and sessions revoked. Cloud revocation may remain pending until confirmed. Historical records and reports will be preserved. A superadmin can restore the student.",
            parent=self.winfo_toplevel(),
        ):
            return
        operation_id = str(uuid.uuid4())
        self._delete_btn.configure(state="disabled")
        def remove():
            operation = self.database.recycle_student(pk, sid, self.actor_token, version, reason, operation_id)
            if operation and self.recognizer is not None:
                try:
                    self.recognizer.load_known_faces()
                except Exception as exc:
                    operation['_cache_refresh_error'] = str(exc)
            return operation
        def completed(operation):
            state = operation.get('state') if operation else None
            status = {
                'pending': 'In Recycle Bin — cloud revocation pending delivery.',
                'verified': 'In Recycle Bin — cloud revocation verified.',
                'failed': 'Action failed — retry available; student remains in Recycle Bin.',
            }.get(state, 'Student moved to the Recycle Bin locally.')
            cache_error = operation.get('_cache_refresh_error') if operation else None
            if cache_error:
                status += ' Gallery refresh failed; archived identities are still rejected by database guards.'
            self._set_status(status, success=state in ('pending', 'verified'), error=state == 'failed')
            self._reload_students()
        def failed(error):
            self._set_status(f"Recycle Bin action failed; the local change was rolled back. {error}", error=True)
            self._on_row_select()
        self._delete_task.run(remove, completed, failed)

    def _restore_selected(self) -> None:
        student = self._resolve_selected_student()
        if student is None or not student.get('is_archived'):
            self._set_status('Select a Recycle Bin entry to restore.', error=True)
            return
        if not self.actor_token or self._actor_role != 'superadmin':
            self._set_status('Only a current superadmin may restore students.', error=True)
            return
        if self._restore_task.busy:
            return
        reason = simpledialog.askstring('Restore Student', 'Reason for restoring this student:',
                                        parent=self.winfo_toplevel())
        if reason is None:
            return
        reason = reason.strip()
        if not reason:
            self._set_status('A reason is required.', error=True)
            return
        name = student.get('name') or student['student_id']
        if not messagebox.askyesno('Restore Student',
            f'Restore {name} to active management? Existing account restrictions remain in force. Old sessions stay revoked; the student must sign in again. Current enrollment eligibility will be recalculated.',
            parent=self.winfo_toplevel()):
            return
        pk, sid = int(student['id']), str(student['student_id'])
        version, operation_id = int(student['archive_version']), str(uuid.uuid4())
        self._restore_btn.configure(state='disabled')
        def restore():
            operation = self.database.restore_student(pk, sid, self.actor_token, version, reason, operation_id)
            if self.recognizer is not None:
                try:
                    self.recognizer.load_known_faces()
                except Exception as exc:
                    operation['_cache_refresh_error'] = str(exc)
            return operation
        def completed(operation):
            state = operation['state']
            status = {'pending': 'Restored locally — cloud restoration pending delivery.',
                      'verified': 'Restored — cloud restoration verified.',
                      'failed': 'Action failed — retry available; restoration remains locally applied.'}.get(state, 'Student restored locally.')
            if operation.get('_cache_refresh_error'):
                status += ' Recognition refresh failed; lifecycle guards remain active.'
            self._set_status(status, success=state in ('pending', 'verified'), error=state == 'failed')
            self._reload_students()
        def failed(error):
            self._set_status(f'Restore failed; the student remains in the Recycle Bin. {error}', error=True)
            self._on_row_select()
        self._restore_task.run(restore, completed, failed)

    def _purge_selected(self):
        student = self._resolve_selected_student()
        if not student or not student.get('is_archived') or self._actor_role != 'superadmin':
            self._set_status('Select a Recycle Bin entry as superadmin.', error=True)
            return
        if self._purge_task.busy or self._restore_task.busy:
            return
        sid = str(student['student_id'])
        confirmation = simpledialog.askstring('Delete Permanently',
            f'This removes the student account, photos, face data and local student history. '
            f'This cannot be undone. Type student ID {sid} to confirm:', parent=self.winfo_toplevel())
        if confirmation != sid:
            return
        reason = simpledialog.askstring('Delete Permanently', 'Reason for permanent deletion:', parent=self.winfo_toplevel())
        if not reason or not reason.strip():
            return
        self._purge_btn.configure(state='disabled')
        self._restore_btn.configure(state='disabled')
        def remove():
            self.database.permanently_delete_student(int(student['id']), sid, self.actor_token,
                int(student['archive_version']), reason)
            if self.recognizer is not None:
                try:
                    self.recognizer.load_known_faces()
                except Exception:
                    return False
            return True
        def completed(refreshed):
            self._set_status('Student permanently deleted. The student ID and username can be registered again.'
                + ('' if refreshed else ' Restart monitoring to refresh the face gallery.'), success=True)
            self._reload_students()
        def failed(error):
            self._set_status(f'Permanent deletion failed: {error}', error=True)
            self._on_row_select()
        self._purge_task.run(remove, completed, failed)

    # ------------------------------------------------------------------
    # View photo (enlarge) modal
    # ------------------------------------------------------------------

    def _view_selected_photo(self) -> None:
        student = self._resolve_selected_student()
        if student is None:
            self._set_status("Select a student to view.", error=True)
            return

        modal = ctk.CTkToplevel(self)
        modal.title(f"Photo — {student.get('name', '')}")
        modal.configure(fg_color=COLOR_BG)
        modal.resizable(False, False)
        modal.transient(self.winfo_toplevel())
        modal.after(120, modal.lift)
        modal.after(200, lambda: self._safe_grab(modal))

        ctk.CTkLabel(
            modal, text=f"{student.get('name', '')}  ·  {student.get('student_id', '')}",
            font=heading_font(15), text_color=COLOR_TEXT,
        ).pack(padx=PADDING, pady=(PADDING, 8))

        photo = student.get("photo")
        img = self._photo_bytes_to_photo(photo, 560, 560) if photo else None
        if img is None:
            ctk.CTkLabel(
                modal, text="No photo on file", font=body_font(13),
                text_color=COLOR_TEXT_MUTED, width=400, height=300,
            ).pack(padx=PADDING, pady=PADDING)
        else:
            lbl = ctk.CTkLabel(modal, text="", image=img)
            lbl._cbvms_photo = img
            lbl.pack(padx=PADDING, pady=(0, PADDING))

        ctk.CTkButton(
            modal, text="Close", width=120, height=34, corner_radius=CORNER_RADIUS,
            fg_color=COLOR_BORDER, hover_color=COLOR_ACCENT_HOVER, command=modal.destroy,
        ).pack(pady=(0, PADDING))

    # ------------------------------------------------------------------
    # Update photo modal (explicit capture)
    # ------------------------------------------------------------------

    def _update_selected_photo(self) -> None:
        if self._selected_pk is None:
            self._set_status("Select a student to update.", error=True)
            return
        if self.recognizer is None:
            self._set_status(
                "Face recognition not ready. Please wait for the model to load.", error=True,
            )
            return
        student = self._resolve_selected_student()
        if student is None:
            self._set_status("Selected student not found.", error=True)
            return
        self._open_update_modal(student)

    def _open_update_modal(self, student: dict) -> None:
        if self._update_close is not None:
            self._update_close()
        target_pk = int(student["id"])

        modal = ctk.CTkToplevel(self)
        modal.title(f"Update Photo — {student.get('name', '')}")
        modal.configure(fg_color=COLOR_BG)
        modal.resizable(False, False)
        modal.transient(self.winfo_toplevel())
        modal.update_idletasks()
        sw, sh = modal.winfo_screenwidth(), modal.winfo_screenheight()
        W, H = 480, 640
        modal.geometry(f"{W}x{H}+{(sw - W) // 2}+{(sh - H) // 2}")
        modal.after(120, modal.lift)
        modal.after(200, lambda: self._safe_grab(modal))

        card = ctk.CTkFrame(modal, fg_color=COLOR_SURFACE, corner_radius=16,
                            border_width=1, border_color=COLOR_BORDER)
        card.pack(fill="both", expand=True, padx=PADDING, pady=PADDING)
        ctk.CTkLabel(
            card, text=student.get("name", ""), font=heading_font(16), text_color=COLOR_TEXT,
        ).pack(pady=(PADDING, 2))

        state: dict = {
            "modal": modal, "step": 0, "angle_frames": {}, "capturing": False,
            "alive": True, "target_pk": target_pk, "target_student_id": student["student_id"],
        }

        def _close() -> None:
            if state.get("capturing"):
                return
            state["alive"] = False
            state["session"].invalidate("Capture cancelled.")
            state["worker_busy"] = False
            self._update_close = None
            for job_key in ("job_tick", "job_detect"):
                if state.get(job_key) is not None:
                    try:
                        modal.after_cancel(state[job_key])
                    except Exception:
                        pass
                    state[job_key] = None
            try:
                modal.grab_release()
            except Exception:
                pass
            modal.destroy()

        state["close"] = _close
        self._update_close = _close

        self._build_capture_wizard(
            card, state, on_finish=self._finish_update, finish_text=_UPDATE_FINISH_TEXT,
        )

        ctk.CTkButton(
            card, text="Cancel", height=30, corner_radius=CORNER_RADIUS,
            fg_color="transparent", hover_color=COLOR_BORDER,
            text_color=COLOR_TEXT_MUTED, command=_close,
        ).pack(pady=(0, PADDING))

        modal.protocol("WM_DELETE_WINDOW", _close)
