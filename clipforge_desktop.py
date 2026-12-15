"""Windows and Linux desktop launcher for local ClipForge accounts. No passwords or tokens handled."""
import os
from pathlib import Path
import subprocess
import shutil
import sys
import webbrowser

from pipeline.workspace_auth import no_links
from pipeline.workspace_setup import inspect_workspace
from clipforge_accounts import default_parent

ROOT = Path(__file__).resolve().parent


def workspace_choices(parent):
    """Enumerate valid local workspace directories only, without reading live credentials."""
    parent = no_links(parent)
    if not parent.is_dir():
        return []
    records = []
    for candidate in sorted(parent.glob('clipforge-*')):
        try:
            path, record = inspect_workspace(candidate)
            records.append((record['username'], path, record['timezone']))
        except (OSError, ValueError):
            continue
    return records


def port_number(value):
    if isinstance(value, bool): raise ValueError('Invalid local port')
    port = int(value)
    if not 1024 <= port <= 65000 or port in (8772, 8871):
        raise ValueError('Choose a workspace port from 1024–65000, excluding 8772 and 8871')
    return port


def account_command(root, operation, *, workspace=None, parent=None, port=8872):
    root = no_links(root)
    base = [sys.executable, str(root/'clipforge_accounts.py')]
    if operation == 'register':
        port = port_number(port)
        parent = no_links(parent)
        if not parent.is_dir(): raise ValueError('Select an existing private storage folder')
        return base + ['register-web','--parent',str(parent),'--port',str(port),'--open-browser','--launch']
    workspace, _ = inspect_workspace(workspace)
    if operation == 'launch':
        return base + ['launch','--workspace',str(workspace),'--port',str(port_number(port))]
    if operation in ('change-password','reset-password'):
        return base + [operation,'--workspace',str(workspace)]
    raise ValueError('Unknown account operation')


def run_console(command):
    # No shell interpolation. A separate visible Windows terminal is essential
    # for interactive passwords, setup codes, and Ctrl+C shutdown. It remains
    # under the user's control; closing the launcher does not kill automation.
    env=dict(os.environ, PYTHONPATH=str(ROOT), PYTHONUTF8='1')
    if os.name == 'nt':
        return subprocess.Popen(command,cwd=ROOT,creationflags=subprocess.CREATE_NEW_CONSOLE,env=env)
    if not sys.platform.startswith('linux'):
        raise RuntimeError('Use the account CLI on this platform')
    # Explicit argv, no shell string or interpolation. An interactive terminal
    # is needed for the password and one-time setup code.
    for name,flags in (('gnome-terminal',['--']),('konsole',['-e']),('xfce4-terminal',['-x']),('xterm',['-e'])):
        terminal=shutil.which(name)
        if terminal:
            return subprocess.Popen([terminal,*flags,*command],cwd=ROOT,env=env,start_new_session=True)
    raise RuntimeError('No supported desktop terminal found. Use Start_ClipForge.sh --register or clipforge_accounts.py from an interactive terminal.')


def main():
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox
    if os.name != 'nt' and not sys.platform.startswith('linux'):
        print('Use clipforge_accounts.py on this platform.'); return 1
    if (ROOT/'workspace.account.json').exists():
        print('Run the desktop launcher from the original installed project.'); return 1
    if os.name != 'nt': os.umask(0o077)
    try: app = tk.Tk()
    except tk.TclError:
        print('No graphical display. Use the account CLI from an interactive terminal.'); return 1
    app.title('ClipForge AI | Workspace launcher'); app.geometry('820x600'); app.minsize(700,550)
    app.configure(bg='#f2f5fa')
    style = ttk.Style(app); style.theme_use('clam')
    style.configure('TFrame',background='#f2f5fa'); style.configure('TLabel',background='#f2f5fa',foreground='#14223b',font=('Segoe UI',10))
    style.configure('Title.TLabel',font=('Segoe UI',22,'bold')); style.configure('TButton',font=('Segoe UI',10),padding=(10,8)); style.configure('Treeview',rowheight=32,font=('Segoe UI',10)); style.configure('Treeview.Heading',font=('Segoe UI',10,'bold'))
    frame = ttk.Frame(app,padding=24); frame.pack(fill='both',expand=True)
    ttk.Label(frame,text='ClipForge AI',style='Title.TLabel').pack(anchor='w')
    ttk.Label(frame,text='WORKSPACE LAUNCHER  /  LOCAL DESKTOP  /  V1.9').pack(anchor='w',pady=(0,14))
    parent = tk.StringVar(value=str(default_parent())); port = tk.StringVar(value='8872'); status = tk.StringVar(value='Select a workspace, or create a new one.'); rows={}
    ttk.Label(frame,text='Private workspace storage folder').pack(anchor='w')
    controls=ttk.Frame(frame); controls.pack(fill='x',pady=(4,12)); ttk.Entry(controls,textvariable=parent).pack(side='left',fill='x',expand=True)
    def browse():
        selected=filedialog.askdirectory(parent=app,title='Select an existing private workspace folder')
        if selected: parent.set(selected); refresh()
    ttk.Button(controls,text='Browse…',command=browse).pack(side='left',padx=6)
    ttk.Button(controls,text='Refresh',command=lambda:refresh()).pack(side='left')
    listing=ttk.Frame(frame); listing.pack(fill='both',expand=True)
    table=ttk.Treeview(listing,columns=('name','timezone','path'),show='headings',selectmode='browse',height=6)
    for col,label,width in [('name','Account',120),('timezone','Display timezone',140),('path','Workspace directory',420)]:
        table.heading(col,text=label);table.column(col,width=width,minwidth=90)
    scrollbar=ttk.Scrollbar(listing,orient='vertical',command=table.yview); table.configure(yscrollcommand=scrollbar.set);scrollbar.pack(side='right',fill='y');table.pack(side='left',fill='both',expand=True)
    def refresh():
        for item in table.get_children():table.delete(item)
        rows.clear()
        try:
            for name,path,tz in workspace_choices(parent.get()):
                item=table.insert('','end',values=(name,tz,str(path))); rows[item]=path
            status.set(f'{len(rows)} workspace(s) found. Create one if this folder is empty.')
        except (OSError,ValueError) as e:status.set(str(e))
    def selected():
        selection=table.selection()
        if not selection or selection[0] not in rows:raise ValueError('Select a registered workspace first')
        return rows[selection[0]]
    def perform(operation):
        try:
            if operation=='register':
                folder=no_links(parent.get())
                if folder==no_links(default_parent()) and not folder.exists():folder.mkdir(parents=True,exist_ok=True)
                command=account_command(ROOT,operation,parent=folder,port=port.get())
            else:
                command=account_command(ROOT,operation,workspace=selected(),port=port.get())
            if operation in ('change-password','reset-password') and not messagebox.askokcancel('Stop the workspace first','Close this workspace and stop its workers before account maintenance. Continue?',parent=app):return
            run_console(command);status.set('Command opened in a separate terminal. Follow its instructions; check errors there.')
        except (ValueError,OSError,RuntimeError) as e:messagebox.showerror('Could not start',str(e),parent=app)
    row=ttk.Frame(frame);row.pack(fill='x',pady=(12,4));ttk.Label(row,text='Workspace port').pack(side='left');ttk.Entry(row,textvariable=port,width=8).pack(side='left',padx=6)
    ttk.Button(row,text='Create workspace',command=lambda:perform('register')).pack(side='left',padx=6);ttk.Button(row,text='Launch selected',command=lambda:perform('launch')).pack(side='left',padx=6)
    def open_workspace():
        try: webbrowser.open(f'http://127.0.0.1:{port_number(port.get())}/')
        except ValueError as e:messagebox.showerror('Invalid port',str(e),parent=app)
    ttk.Button(row,text='Open in browser',command=open_workspace).pack(side='left')
    row2=ttk.Frame(frame);row2.pack(fill='x',pady=4)
    ttk.Button(row2,text='Change password',command=lambda:perform('change-password')).pack(side='left',padx=(0,6));ttk.Button(row2,text='Local password reset',command=lambda:perform('reset-password')).pack(side='left',padx=6);ttk.Button(row2,text='Open existing Master Control',command=lambda:webbrowser.open('http://127.0.0.1:8772/')).pack(side='left',padx=6)
    ttk.Label(frame,textvariable=status,wraplength=710).pack(anchor='w',pady=(12,0))
    ttk.Label(frame,text='Passwords stay in the existing setup/login flow. Keep terminals open; use Stop all before Ctrl+C. Existing Master Control must already be running.',wraplength=710).pack(anchor='w',pady=(5,0))
    refresh(); app.mainloop(); return 0


if __name__=='__main__':raise SystemExit(main())
