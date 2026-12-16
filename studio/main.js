// map studio: one window, no tabs, no address bar.
const { app, BrowserWindow, shell } = require("electron");
const fs = require("fs");

function token() {
  try {
    return fs.readFileSync(require("path").join(process.env.MYMAPS_HOME || require("path").join(app.getPath("home"), ".local/share/my-maps"), "token"), "utf8").trim();
  } catch {
    return "";
  }
}

function createWindow() {
  const win = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 1000,
    minHeight: 640,
    backgroundColor: "#000000",
    title: "map studio",
    autoHideMenuBar: true,
    webPreferences: { contextIsolation: true, nodeIntegration: false },
  });
  win.loadURL(`http://127.0.0.1:8840/?k=${encodeURIComponent(token())}`);
  // anything outside the app opens in the real browser, not in the studio
  win.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url);
    return { action: "deny" };
  });
}

app.whenReady().then(createWindow);
app.on("window-all-closed", () => app.quit());
