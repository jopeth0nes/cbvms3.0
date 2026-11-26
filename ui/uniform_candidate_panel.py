"""Shared candidate controls. Catalog reads, snapshots and job operations stay off Tk."""
from pathlib import Path
import time
import customtkinter as ctk

from core.uniform_dataset import CATEGORIES
from core.uniform_candidate import NORMAL_TRAINING_MIN_PER_CLASS
from ui.background_task import BackgroundTask
from ui.scrolling import ScrollableFrame
from ui.components import COLOR_BG, COLOR_ACCENT, COLOR_TEXT_MUTED, heading_font

TRAIN_ACTION = 'Train Model with Training-Ready Photos'
_ERRORS = {}  # Rejected actions survive window navigation until explicitly dismissed/retried.

ACTIVE_STATES = {'preparing', 'running', 'cancel_requested'}


def _job_status(service, run_id):
    return {**service.status(run_id), 'training_slot_busy': service.is_busy()}


class CandidateTrainingWindow(ctk.CTkToplevel):
    def __init__(self, master, service, candidates_root, *, training_busy=lambda: False):
        super().__init__(master)
        self.title(TRAIN_ACTION)
        self.geometry('940x780')
        self.minsize(820, 500)
        self.transient(master.winfo_toplevel())
        self.service, self.candidates_root = service, Path(candidates_root)
        self.training_busy = training_busy
        self.task = BackgroundTask(self)
        self.summary = {}
        self.current = {}
        self.run_id = None
        self.selected_run_id = None
        self._poll = None
        self._closed = False
        self._starting = False
        self._persistent_error = _ERRORS.get(str(self.candidates_root))
        self._banner_key = None
        self._last_summary = 0.0
        self._animated = False
        self.notification_count = 0
        self.protocol('WM_DELETE_WINDOW', self.destroy)
        self.bind('<Escape>', lambda e: self.destroy())
        body = ScrollableFrame(self, fg_color=COLOR_BG)
        body.pack(fill='both', expand=True)
        ctk.CTkLabel(body, text=TRAIN_ACTION, font=heading_font()).pack(anchor='w', padx=14, pady=10)
        self.coverage = ctk.CTkLabel(body, text='Reading processed dataset…', justify='left', anchor='w', wraplength=850)
        self.coverage.pack(fill='x', padx=14, pady=6)
        self.readiness = ctk.CTkLabel(body, text='', justify='left', anchor='w', wraplength=850)
        self.readiness.pack(fill='x', padx=14, pady=6)
        ctk.CTkLabel(body, text=(
            'Only training-ready crops in the three garment categories are included. Unresolved quality or association failures are excluded. '
            'Unable to assess is an uncertainty outcome, not a clothing class.\n'
            f'At least {NORMAL_TRAINING_MIN_PER_CLASS} eligible unique photos in EACH category (Campus Uniform, Organizational Shirt, Wrong Uniform) '
            'are required for an experiment; this minimum is not evidence of accuracy. Exact copies count once. '
            'Unknown provenance stays together. Insufficient independent groups prevent independent evaluation.\n'
            'Candidates use the local YOLOv8n classifier with a versioned three-class head and live-compatible 224 px letterboxing. '
            'No automatic mirroring, architecture downloads, or active-model replacement.'),
            justify='left', anchor='w', wraplength=850, text_color=COLOR_TEXT_MUTED).pack(fill='x', padx=14, pady=8)
        config = ctk.CTkFrame(body, fg_color='transparent')
        config.pack(fill='x', padx=14, pady=6)
        self.options = {}
        for name, title, values, default in (
            ('epochs', 'Epochs', ['1', '2', '5', '10', '20', '40'], '5'),
            ('batch', 'Batch size', ['2', '4', '8', '16'], '4'),
            ('threads', 'CPU threads', ['1', '2', '3', '4'], '2')):
            ctk.CTkLabel(config, text=title).pack(side='left', padx=(0, 6))
            menu = ctk.CTkOptionMenu(config, values=values, width=95)
            menu.set(default)
            menu.pack(side='left', padx=(0, 16))
            self.options[name] = menu
        ctk.CTkLabel(body, text=(
            'Training uses CPU by default. Stay on Training to keep Live Monitor analysis paused; returning to Live Monitor can cause resource contention. '
            'Camera ownership is unchanged. Another Training job must finish first.\n'
            'Closing this window does not stop the job. Use Cancel; reopen here to recover its status. '
            'Resume continues from the last complete epoch with the frozen dataset and original configuration.'),
            justify='left', anchor='w', wraplength=850).pack(fill='x', padx=14, pady=8)
        self.accelerator = ctk.CTkCheckBox(body, text='Allow supported CUDA or Apple MPS acceleration (CPU fallback)')
        self.accelerator.pack(anchor='w', padx=14, pady=6)
        self.ack = ctk.CTkCheckBox(body, text='I understand training can compete with live monitoring', command=self._buttons)
        self.ack.pack(anchor='w', padx=14, pady=6)
        actions = ctk.CTkFrame(body, fg_color='transparent')
        actions.pack(fill='x', padx=10, pady=8)
        self.start_button = ctk.CTkButton(actions, text=TRAIN_ACTION, width=310, state='disabled', command=self.start)
        self.start_button.pack(side='left', padx=4)
        self.cancel_button = ctk.CTkButton(actions, text='Cancel', width=90, state='disabled', command=self.cancel)
        self.cancel_button.pack(side='left', padx=4)
        self.resume_button = ctk.CTkButton(actions, text='Resume', width=90, state='disabled', command=self.resume)
        self.resume_button.pack(side='left', padx=4)
        self.refresh_button = ctk.CTkButton(actions, text='Refresh', width=90, command=self.refresh)
        self.refresh_button.pack(side='left', padx=4)
        self.stage_label = ctk.CTkLabel(body, text='Reading training status…', anchor='w', font=heading_font())
        self.stage_label.pack(fill='x', padx=14, pady=4)
        self.error_label = ctk.CTkLabel(body, text='', anchor='w', justify='left', wraplength=850)
        self.error_label.pack(fill='x', padx=14)
        feedback = ctk.CTkFrame(body)
        feedback.pack(fill='x', padx=14, pady=4)
        self.result_banner = ctk.CTkLabel(feedback, text='', anchor='w', justify='left', wraplength=800)
        self.result_banner.pack(fill='x', padx=8)
        for text, command in [('View details', lambda: self.open_details(False)),
                              ('Open training log', lambda: self.open_details(True)),
                              ('Dismiss result / error', self.dismiss_feedback)]:
            ctk.CTkButton(feedback, text=text, command=command).pack(side='left', padx=4, pady=6)
        self.details_task = BackgroundTask(self)
        self.run_picker = ctk.CTkOptionMenu(body, values=['Latest candidate'], command=self.select_run)
        self.run_picker.pack(fill='x', padx=14, pady=8)
        self.progress = ctk.CTkProgressBar(body, progress_color=COLOR_ACCENT)
        self.progress.set(0)
        self.progress.pack(fill='x', padx=14, pady=8)
        self.message = ctk.CTkLabel(body, text='Reading job status…', justify='left', anchor='w', wraplength=850)
        self.message.pack(fill='x', padx=14, pady=8)
        self.artifact = ctk.CTkLabel(body, text='', justify='left', anchor='w', wraplength=850, text_color=COLOR_TEXT_MUTED)
        self.artifact.pack(fill='x', padx=14, pady=8)
        ctk.CTkLabel(body, text='Open Uniform Check → Evaluation & Models for independent evaluation and deployment review. Training alone establishes neither accuracy nor activation eligibility.',
                     justify='left', anchor='w', wraplength=850).pack(fill='x', padx=14, pady=8)
        self.refresh()

    def _buttons(self):
        active = self._starting or self.current.get('status') in ACTIVE_STATES
        available = not self.task.busy and not self.training_busy() and not self.current.get('training_slot_busy')
        self.start_button.configure(state='normal' if available and not active and self.summary.get('eligible') and self.ack.get() else 'disabled')
        self.cancel_button.configure(state='normal' if active and not self.task.busy and self.current.get('status') != 'cancel_requested' else 'disabled')
        self.resume_button.configure(state='normal' if available and not active and self.current.get('resumable') and self.ack.get() else 'disabled')
        self.refresh_button.configure(state='disabled' if self.task.busy else 'normal')
        self.run_picker.configure(state='disabled' if self.task.busy else 'normal')
        for menu in self.options.values():
            menu.configure(state='disabled' if active or self.task.busy else 'normal')

    def _schedule(self):
        if self._poll is not None:
            self.after_cancel(self._poll)
        self._poll = self.after(500, self._tick)

    def _tick(self):
        self._poll = None
        if not self._closed:
            if self.task.busy:
                self._schedule()
            else:
                service, summary, run_id = self.service, self.summary, self.selected_run_id
                refresh_summary = time.monotonic() - self._last_summary >= 3
                if refresh_summary:
                    self._last_summary = time.monotonic()
                self.task.run(lambda: (service.summary() if refresh_summary else summary, _job_status(service, run_id)), self._loaded, self._failure)

    def _failure(self, error):
        self._persistent_error = str(error)
        _ERRORS[str(self.candidates_root)] = str(error)
        self.error_label.configure(text=str(error))
        self.message.configure(text=str(error))
        if not self.task.busy:
            self._starting = False
            if not self.run_id:
                self.stage_label.configure(text='Start rejected — see reason below')
                self._animate(False)
        self._buttons()
        self._schedule()

    def refresh(self):
        if self.task.busy:
            self._schedule()
            return
        service, run_id = self.service, self.selected_run_id
        self._last_summary = time.monotonic()
        # A fresh catalog summary is required each time; processing may finish elsewhere.
        self.task.run(lambda: (service.summary(), _job_status(service, run_id), service.list_runs()), self._loaded, self._failure)
        self._buttons()

    def _loaded(self, result):
        self.summary, current = result[:2]
        if len(result) > 2:
            choices = ['Latest candidate'] + [f"{row['run_id']} • {row['status']}" for row in result[2]]
            self.run_picker.configure(values=choices)
            if self.selected_run_id:
                choice = next((c for c in choices if c.startswith(self.selected_run_id)), 'Latest candidate')
                self.run_picker.set(choice)
        self.current = current or {}
        self.run_id = self.current.get('run_id')
        lines = []
        for category in ('campus_uniform', 'organizational_shirt', 'other_clothing'):
            groups = self.summary.get('groups_by_category', {}).get(category, {})
            lines.append(f"{CATEGORIES[category]}: {self.summary.get('training_ready_by_category', self.summary.get('approved_by_category', {})).get(category, 0)} training-ready • "
                         f"{self.summary.get('included_by_category', {}).get(category, 0)} eligible unique photos/included • "
                         f"{groups.get('known', 0)} known related groups • {groups.get('unknown', 0)} unknown-provenance group(s)")
        lines.append(f"Pending: {self.summary.get('pending', 0)} • Excluded: {self.summary.get('excluded', 0)} • "
                     f"Quality/association blocked: {self.summary.get('quality_blocked', 0)}")
        self.coverage.configure(text='Current dataset eligibility (updates automatically):\n' + '\n'.join(lines))
        reasons = self.summary.get('reasons', [])
        self.readiness.configure(text=('Eligible for experimental training.' if self.summary.get('eligible') else 'Training blocked.')
                                 + ('\n' + '\n'.join(reasons) if reasons else ''))
        state = self.current.get('status', 'idle')
        epoch, epochs = self.current.get('epoch', 0), self.current.get('epochs', 0)
        stage = self.current.get('stage') or ('preparing' if state == 'preparing' else 'training' if state in ACTIVE_STATES else state)
        names = {'preparing': 'Preparing photos', 'loading_model': 'Loading model', 'training': 'Training',
                 'validating': 'Validating', 'saving': 'Saving', 'completed': 'Completed', 'cancelled': 'Cancelled',
                 'failed': 'Failed', 'interrupted': 'Interrupted', 'idle': 'Ready to start'}
        self.stage_label.configure(text=names.get(stage, stage.replace('_', ' ').title()))
        batches = self.current.get('batches_total') or 0
        batch = self.current.get('batch_completed') or 0
        current_epoch = self.current.get('current_epoch') or epoch
        unknown = state in ACTIVE_STATES and (stage != 'training' or not batches)
        self._animate(unknown)
        fraction = (max(0, current_epoch - 1) + batch / batches) / epochs if batches and epochs and stage == 'training' else epoch / epochs if epochs else 0
        self.progress.set(1 if state == 'completed' else min(.99, max(0, fraction)))
        self.message.configure(text=f"{state.replace('_', ' ').capitalize()} • epoch {epoch}/{epochs}\n" + self.current.get('message', 'No candidate job yet.'))
        self.artifact.configure(text=('Candidate bundle: ' + str(self.candidates_root / self.run_id) + '\nLogs: train.log • Frozen manifest, mapping, configuration and recovery checkpoint are stored in this bundle.') if self.run_id else '')
        if self.current.get('training_slot_busy') and state not in ACTIVE_STATES:
            self.message.configure(text='The training slot is occupied. Starting or resuming is available after it is released.')
        if self.training_busy():
            self.message.configure(text='Another Training operation is running. Finish it before starting or resuming a candidate.')
        elapsed = self.current.get('elapsed_seconds')
        elapsed_text = f'{elapsed:.0f}s' if isinstance(elapsed, (int, float)) else 'unavailable'
        device = self.current.get('device') or (self.current.get('runtime_resources') or {}).get('device') or 'not reported yet'
        detail = (f"\nJob: {self.run_id or 'not created'} • Elapsed: {elapsed_text} • Actual device: {device}"
                  f"\nEpoch {current_epoch}/{epochs} • Batch {batch}/{batches or '?'} • Checkpoint epoch: {epoch}"
                  f"\nLast progress: {self.current.get('progress_updated_at') or self.current.get('updated_at') or 'not reported'}")
        if self.current.get('accelerator_fallback'):
            detail += '\n' + str(self.current['accelerator_fallback'])
        if self.current.get('progress_stale'):
            detail += '\nProgress information is stale. Open training log or View details; the worker may still be busy.'
        self.message.configure(text=self.message.cget('text') + detail)
        if self._persistent_error:
            self.error_label.configure(text=self._persistent_error)
        terminal = state in {'completed', 'failed', 'cancelled', 'interrupted'}
        key = self.current.get('outcome_key') or f'{self.run_id}|{state}'
        if terminal and not self.current.get('result_dismissed'):
            if self._banner_key != key:
                self.notification_count += 1
                self._banner_key = key
            self.result_banner.configure(text=f"{state.title()} • Job {self.run_id} • Elapsed {elapsed_text}\n"
                                         + self.current.get('message', '') + '\nCandidate completion does not activate a production model.')
        else:
            self.result_banner.configure(text='')
        self._buttons()
        self._schedule()

    def _animate(self, enabled):
        if enabled != self._animated:
            self.progress.stop()
            self.progress.configure(mode='indeterminate' if enabled else 'determinate')
            if enabled:
                self.progress.start()
            self._animated = enabled

    def dismiss_feedback(self):
        self._persistent_error = None
        _ERRORS.pop(str(self.candidates_root), None)
        self.error_label.configure(text='')
        if self.run_id and self.current.get('status') in {'completed', 'failed', 'cancelled', 'interrupted'}:
            service, run_id, key = self.service, self.run_id, self.current.get('outcome_key')
            self.details_task.run(lambda: service.dismiss_result(run_id, key), lambda _: self.refresh(), self._failure)

    def open_details(self, log):
        if not self.run_id:
            self.error_label.configure(text=f'No job has been created. Candidate folder: {self.candidates_root}. ' + (self._persistent_error or 'Click Start after eligibility and acknowledgment.'))
            return
        service, run_id = self.service, self.run_id
        def show(text):
            window = ctk.CTkToplevel(self)
            window.title(('Training log' if log else 'Training details') + ' — ' + run_id)
            window.geometry('900x600')
            box = ctk.CTkTextbox(window)
            box.pack(fill='both', expand=True)
            box.insert('1.0', text)
            box.configure(state='disabled')
        self.details_task.run(lambda: service.read_job_details(run_id, log=log), show, self._failure)

    def select_run(self, value):
        self.selected_run_id = None if value == 'Latest candidate' else value.split(' • ')[0]
        self.refresh()

    def _operate(self, operation, message, *, launching=False):
        if self.task.busy:
            return
        self._persistent_error = None
        _ERRORS.pop(str(self.candidates_root), None)
        self.error_label.configure(text='')
        self.message.configure(text=message)
        if launching:
            self._starting = True
            self.stage_label.configure(text='Starting training…')
            self._animate(True)
        def accepted(run_id):
            self._starting = False
            if launching:
                self.selected_run_id = self.run_id = run_id
            self.refresh()
        self.task.run(operation, accepted, self._failure)
        self._buttons()

    def start(self):
        if self.task.busy or self._starting:
            return
        if self.training_busy() or not self.summary.get('eligible') or not self.ack.get():
            self._failure('Start rejected: finish other training, provide five eligible unique photos in each category, and select the resource acknowledgment.')
            return
        config = {name: int(menu.get()) for name, menu in self.options.items()}
        config.update(min_per_class=NORMAL_TRAINING_MIN_PER_CLASS, synthetic_smoke=False, allow_accelerator=bool(self.accelerator.get()))
        service = self.service
        self.selected_run_id = None
        self.run_picker.set('Latest candidate')
        self._operate(lambda: service.start(config), 'Starting training…', launching=True)

    def cancel(self):
        if self.run_id and self.current.get('status') in ACTIVE_STATES:
            service, run_id = self.service, self.run_id
            self._operate(lambda: service.cancel(run_id), 'Requesting cancellation; waiting for a safe checkpoint…')

    def resume(self):
        if self.task.busy or self.training_busy() or not self.current.get('resumable') or not self.ack.get():
            return
        service, run_id = self.service, self.run_id
        self._operate(lambda: service.resume(run_id), 'Starting training… validating frozen checkpoint.', launching=True)

    def destroy(self):
        self._closed = True
        self.progress.stop()
        if self._poll is not None:
            self.after_cancel(self._poll)
            self._poll = None
        super().destroy()
