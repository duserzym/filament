"""KD33 dead-time walkthrough, also deterministic without a visible window."""
from pathlib import Path

from PySide6 import QtCore, QtWidgets

from rawtims.parity import drive_path
from rawtims.recalculation import load_dead_time_walkthrough
from rawtims_gui.workspace import Workspace

NAMES = ('KD33_z1_Pb.trip', 'KD33_z1_U_partial.trip')
STEPS = {
    1: 'Review KD33 z1 Pb + U. Choose “Unify Pb and U selection…” and confirm each preview to create editable versions.',
    2: 'In Corrections › Reduction, use the raw route, change Pb Daly dead time from 36.3 to 40 ns, then Apply. U stays as acquired.',
    3: 'Inspect the parameter and ratio diff. Undo/Redo restores both values and parameters. Next: export.',
    4: 'Review the Export preview with the unified selections, then save CSV or XLSX.',
    5: 'Send to IDTIMS_UPbRPy saves a contract CSV and opens the age app when configured. Date calculations happen there.',
}
REFERENCE = ('Legacy-mask reference dates (Ma), from the separate age engine: '
             '206/238 545.724 → 546.138; 207/235 545.752 → 545.409; '
             '207/206 545.868 → 542.367. A shared-cycle export has different masks; these are reference values, not live dates.')


def examples_folder(settings):
    return Path(settings.value('walkthrough/examples', str(drive_path()), type=str)).expanduser()


def availability(folder):
    missing = [name for name in NAMES if not (Path(folder) / name).is_file()]
    return ('Examples unavailable: ' + ', '.join(missing) + '. Choose the examples folder in Help.') if missing else ''


class Walkthrough(QtCore.QObject):
    def __init__(self, window, bar):
        super().__init__(window)
        self.window = window
        self.step = 0
        self.synthetic = False
        self.label = QtWidgets.QLabel()
        self.label.setWordWrap(True)
        self.label.setMinimumWidth(0)
        layout = QtWidgets.QVBoxLayout(bar)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(self.label)
        row = QtWidgets.QHBoxLayout()
        self.back = QtWidgets.QPushButton('Back')
        self.next = QtWidgets.QPushButton('Next')
        self.shared = QtWidgets.QPushButton('Unify Pb and U selection…')
        self.close = QtWidgets.QPushButton('Close walkthrough')
        for button in (self.back, self.next, self.shared, self.close):
            row.addWidget(button)
        row.addStretch()
        layout.addLayout(row)
        self.bar = bar
        bar.hide()
        self.back.clicked.connect(lambda: self.set_step(max(1, self.step-1)))
        self.next.clicked.connect(self.advance)
        self.shared.clicked.connect(self.use_shared)
        self.close.clicked.connect(bar.hide)

    def start(self, *, folder=None, step=1, synchronous=False):
        self.synthetic = False
        folder = Path(folder) if folder else examples_folder(self.window.settings)
        problem = availability(folder)
        if problem:
            self.window.statusBar().showMessage(problem)
            return False
        if not self.window.maybe_save('walkthrough'):
            return False
        def install(analyses):
            workspace = Workspace(self.window.workspace.remembered)
            workspace.add(analyses)
            self.window._install_workspace(workspace, None, None)
            self.set_step(step, scripted=synchronous)
        if synchronous:
            install(load_dead_time_walkthrough(folder))
        else:
            self.window.reduction_controller.start_worker(lambda: load_dead_time_walkthrough(folder), install,
                                                          lambda message: self.window.statusBar().showMessage(message))
        return True

    def start_fixture(self, path, *, step=3):
        """Offline smoke walkthrough using an explicitly supplied synthetic run."""
        from rawtims.analysis import Analysis
        from rawtims.readers import open_run
        self.synthetic = True
        workspace = Workspace(self.window.workspace.remembered)
        workspace.add([Analysis(open_run(path))])
        self.window._install_workspace(workspace, None, None)
        self.set_step(step, scripted=True)
        if step >= 3 and self.window.analysis.run.reduction_parameters.daly_dead_time_ns != 40:
            raise RuntimeError('Synthetic walkthrough Apply failed: ' + self.window.reduction_panel.status.text())
        return True

    def set_step(self, step, *, scripted=False):
        w = self.window
        if scripted and step >= 2 and not self.use_shared(scripted=True):
            raise RuntimeError('Walkthrough requires Unify selection before Apply.')
        if step <= 3 or scripted:
            fraction = w.workspace.fractions[0]
            if w.analysis is not fraction.pb:
                w.select_run(fraction, 'Pb')
        if step >= 2 and (step <= 3 or scripted):
            w.show_correction_page('Reduction')
            if w.analysis.run.reduction_parameters.daly_dead_time_ns != 40:
                w.reduction_panel.dead_time.setText('40')
                if w.reduction_controller.support.get(w.analysis, (False, ''))[0]:
                    w.reduction_panel.route.setCurrentIndex(1)
        if scripted and step >= 3:
            # Headless uses the identical Apply path. Raw availability is verified
            # synchronously here so screenshots do not depend on event-loop timing.
            a = w.analysis
            from dataclasses import replace

            from rawtims.reduction_params import as_acquired
            from rawtims.reprocess import reprocess
            try:
                reprocess(a.run, replace(as_acquired(a.run), route='raw'))
            except (ValueError, OSError) as error:
                w.reduction_controller.probed(a, (False, str(error)))
            else:
                w.reduction_controller.probed(a, (True, 'Decoded and verified raw/workbook correspondence.'))
                w.reduction_panel.route.setCurrentIndex(1)
            expected = w.reduction_panel.parameters()
            w.reduction_controller.apply(synchronous=True)
            if a.run.reduction_parameters != expected:
                raise RuntimeError('Walkthrough Apply failed: ' + w.reduction_panel.status.text())
        if step >= 4:
            w.set_workflow_step('Export')
        self.step = step
        self.label.setText(f'Walkthrough {step}/5 · {STEPS[step]}' if not self.synthetic else
                           f'SYNTHETIC walkthrough {step}/5 · Workbook dead-time demonstration (40 ns); invented signals, no KD33 reference dates.')
        self.label.setToolTip('Invented fixture; no reference dates.' if self.synthetic else REFERENCE)
        self.shared.setVisible(step == 1)
        self.back.setEnabled(step > 1)
        self.next.setEnabled(step < 5)
        self.bar.show()

    def advance(self):
        if any(a.frozen for a in self.window.workspace.analyses()):
            self.label.setText('Choose “Unify Pb and U selection…” and confirm each preview before continuing. A run is still frozen.')
            self.shared.show()
            return
        if self.step == 2 and self.window.workspace.fractions[0].pb.run.reduction_parameters.daly_dead_time_ns != 40:
            self.label.setText('Set the Pb Daly dead time to 40 ns and press Apply before continuing.')
            return
        self.set_step(min(5, self.step+1))

    def use_shared(self, *, scripted=False):
        w = self.window
        try:
            for fraction in w.workspace.fractions:
                for element, a in (('Pb', fraction.pb), ('U', fraction.u)):
                    if a is None or not a.frozen:
                        continue
                    w.select_run(fraction, element)
                    if scripted:
                        # Scripted starts explicitly accept the same preview and
                        # migration; never edit the frozen parent in place.
                        a.unify_preview()
                        w.use_union_of_rejections()
                    else:
                        w.preview_unify_selection()
                    if a.frozen:
                        self.label.setText('Selection is still frozen. Confirm Unify selection for Pb and U before continuing.')
                        return False
        finally:
            w.select_run(w.workspace.fractions[0], 'Pb')
        self.label.setText('Pb and U selections are ready. Next: change Pb dead time to 40 ns and Apply.')
        return True
