"""Windows and Linux desktop launcher for local ClipForge accounts. No passwords or tokens handled."""
import os
from pathlib import Path
import subprocess
import shutil
import socket
import time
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
        return base + ['launch','--open-browser','--workspace',str(workspace),'--port',str(port_number(port))]
    if operation in ('change-password','reset-password'):
        return base + [operation,'--workspace',str(workspace)]
    if operation == 'delete-workspace':
        from pipeline.release_guard import MARKER
        if not (workspace/MARKER).is_file():
            raise ValueError('Only restricted managed workspaces support this operation.')
        return [sys.executable,str(root/'tools/workspace_erase.py'),'--workspace',str(workspace),'--apply','--revoke-and-erase']
    raise ValueError('Unknown account operation')


def original_master_command(root):
    """Start only a separately selected legacy source installation."""
    root=no_links(root)
    if (root/'workspace.account.json').exists() or (root/'CLIPFORGE_LOCAL_ONLY.txt').exists():
        raise ValueError('Select the original developer project, not a managed workspace or desktop candidate.')
    from pipeline.channel_lifecycle import configurations
    if not (root/'clipforge.py').is_file() or not any(p.name=='config.yaml' for p in configurations(root).values()):
        raise ValueError('Select your original ClipForge project folder containing the existing channel configurations.')
    # A normal Linux venv uses a symlink for its interpreter. Keep that argv
    # so Python finds pyvenv.cfg, while rejecting linked environment directories.
    environment=no_links(root/'.venv'/('Scripts' if os.name=='nt' else 'bin'))
    python=environment/('python.exe' if os.name=='nt' else 'python')
    if not python.is_file():raise ValueError('The selected project has no local Python virtual environment.')
    return [str(python),'-u',str(root/'clipforge.py'),'master','--port','8772','--autostart']


def port_is_open(port):
    try:
        with socket.create_connection(('127.0.0.1',port),timeout=.3):return True
    except OSError:return False


def run_console(command, *, root=None, keep_console_on_error=True):
    # No shell interpolation. A separate visible Windows terminal is essential
    # for interactive passwords, setup codes, and Ctrl+C shutdown. It remains
    # under the user's control; closing the launcher does not kill automation.
    root=no_links(ROOT if root is None else root)
    env=dict(os.environ, PYTHONPATH=str(root), PYTHONUTF8='1')
    if keep_console_on_error:env['CLIPFORGE_DESKTOP_KEEP_CONSOLE']='1'
    else:env.pop('CLIPFORGE_DESKTOP_KEEP_CONSOLE',None)
    if os.name == 'nt':
        return subprocess.Popen(command,cwd=root,creationflags=subprocess.CREATE_NEW_CONSOLE,env=env)
    if not sys.platform.startswith('linux'):
        raise RuntimeError('Use the account CLI on this platform')
    # Explicit argv, no shell string or interpolation. An interactive terminal
    # is needed for the password and one-time setup code.
    for name,flags in (('gnome-terminal',['--']),('ptyxis',['--']),('kgx',['--']),('konsole',['-e']),('xfce4-terminal',['-x']),('xterm',['-e']),('xdg-terminal-exec',['--'])):
        terminal=shutil.which(name)
        if terminal:
            return subprocess.Popen([terminal,*flags,*command],cwd=root,env=env,start_new_session=True)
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
    app.title('ClipForge AI | Workspace launcher'); app.geometry('860x660'); app.minsize(740,620)
    app.configure(bg='#f2f5fa')
    style = ttk.Style(app); style.theme_use('clam')
    style.configure('TFrame',background='#f2f5fa'); style.configure('TLabel',background='#f2f5fa',foreground='#14223b',font=('Segoe UI',10))
    style.configure('Title.TLabel',font=('Segoe UI',22,'bold')); style.configure('TButton',font=('Segoe UI',10),padding=(10,8)); style.configure('Treeview',rowheight=32,font=('Segoe UI',10)); style.configure('Treeview.Heading',font=('Segoe UI',10,'bold'))
    frame = ttk.Frame(app,padding=24); frame.pack(fill='both',expand=True)
    ttk.Label(frame,text='ClipForge AI',style='Title.TLabel').pack(anchor='w')
    ttk.Label(frame,text='LOCAL WORKSPACES  /  V2.0.6').pack(anchor='w',pady=(0,14))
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
        selection=table.selection(); previous=rows.get(selection[0]) if selection else None
        for item in table.get_children():table.delete(item)
        rows.clear()
        try:
            for name,path,tz in workspace_choices(parent.get()):
                item=table.insert('','end',values=(name,tz,str(path))); rows[item]=path
                if path==previous:table.selection_set(item)
            status.set(f'{len(rows)} workspace(s) found. Create one if this folder is empty.')
        except (OSError,ValueError) as e:status.set(str(e))
    def selected():
        selection=table.selection()
        if not selection or selection[0] not in rows:raise ValueError('Select a registered workspace first')
        return rows[selection[0]]
    def watch_registration(proc,folder,before,deadline):
        if parent.get()!=str(folder):return
        try:
            after={p for _,p,_ in workspace_choices(folder)}
            if after-before:
                refresh();status.set('New workspace created. Sign in through its browser window.');return
        except (OSError,ValueError) as exc:
            status.set(str(exc));return
        if (os.name=='nt' and proc.poll() is not None) or time.monotonic()>=deadline:
            status.set('Setup ended. If no workspace appeared, check its terminal and retry.');return
        app.after(1500,lambda:watch_registration(proc,folder,before,deadline))
    def perform(operation):
        try:
            if operation=='register':
                folder=no_links(parent.get())
                if folder==no_links(default_parent()) and not folder.exists():folder.mkdir(parents=True,exist_ok=True)
                parent.set(str(folder))
                before={p for _,p,_ in workspace_choices(folder)}
                command=account_command(ROOT,operation,parent=folder,port=port.get())
            else:
                command=account_command(ROOT,operation,workspace=selected(),port=port.get())
            if operation in ('change-password','reset-password') and not messagebox.askokcancel('Stop the workspace first','Close this workspace and stop its workers before account maintenance. Continue?',parent=app):return
            if operation=='delete-workspace' and not messagebox.askokcancel('Permanently delete selected workspace','Stop all its workers and close Master first. This removes ALL files and media in the selected workspace after Google grant review. Remote videos and external files remain. Shared Google grants may affect other installations. Continue to confirmation?',parent=app):return
            proc=run_console(command);status.set('Workspace command started. Check the terminal for setup or sign-in instructions.')
            if operation=='register':app.after(1000,lambda:watch_registration(proc,folder,before,time.monotonic()+610))
        except (ValueError,OSError,RuntimeError) as e:messagebox.showerror('Could not start',str(e),parent=app)
    row=ttk.Frame(frame);row.pack(fill='x',pady=(12,4));ttk.Label(row,text='Workspace port').pack(side='left');ttk.Entry(row,textvariable=port,width=8).pack(side='left',padx=6)
    ttk.Button(row,text='Create workspace',command=lambda:perform('register')).pack(side='left',padx=6);ttk.Button(row,text='Launch selected',command=lambda:perform('launch')).pack(side='left',padx=6)
    def open_workspace():
        try: webbrowser.open(f'http://127.0.0.1:{port_number(port.get())}/')
        except ValueError as e:messagebox.showerror('Invalid port',str(e),parent=app)
    ttk.Button(row,text='Open in browser',command=open_workspace).pack(side='left')
    row2=ttk.Frame(frame);row2.pack(fill='x',pady=4)
    ttk.Button(row2,text='Change password',command=lambda:perform('change-password')).pack(side='left',padx=(0,6));ttk.Button(row2,text='Local password reset',command=lambda:perform('reset-password')).pack(side='left',padx=6)
    ttk.Button(row2,text='Delete workspace…',command=lambda:perform('delete-workspace')).pack(side='left',padx=6)
    original=ttk.LabelFrame(frame,text='Original installation (separate channels and history)',padding=8);original.pack(fill='x',pady=(10,2))
    def open_original():
        if not port_is_open(8772):
            status.set('Original Master is not listening on port 8772. Start it from its original project folder or use Start original automation.');return
        webbrowser.open('http://127.0.0.1:8772/')
    def start_original():
        if port_is_open(8772):open_original();return
        folder=filedialog.askdirectory(parent=app,title='Select your original ClipForge project directory')
        if not folder:return
        try:
            project=no_links(folder); command=original_master_command(project)
            if not messagebox.askokcancel('Start original automation','Start the original Master with all enabled profiles under their saved settings? Existing channels, uploads and history remain in that project.',parent=app):return
            proc=run_console(command,root=project,keep_console_on_error=False)
            status.set('Starting the original Master. It retains its own settings, media and upload schedules.')
            deadline=time.monotonic()+40
            def wait_original():
                if port_is_open(8772):open_original();status.set('Original Master is available on port 8772.');return
                if (os.name=='nt' and proc.poll() is not None) or time.monotonic()>=deadline:status.set('Original Master did not start. Check its terminal.');return
                app.after(800,wait_original)
            app.after(500,wait_original)
        except (OSError,ValueError,RuntimeError) as exc:messagebox.showerror('Could not start original Master',str(exc),parent=app)
    ttk.Button(original,text='Open original Master',command=open_original).pack(side='left',padx=4)
    ttk.Button(original,text='Start original automation…',command=start_original).pack(side='left',padx=4)
    ttk.Label(frame,textvariable=status,wraplength=710).pack(anchor='w',pady=(12,0))
    ttk.Label(frame,text='Your local accounts and original installation use separate storage. Keep terminals open; use Stop all before Ctrl+C.',wraplength=710).pack(anchor='w',pady=(5,0))
    refresh(); app.mainloop(); return 0


if __name__=='__main__':raise SystemExit(main())
