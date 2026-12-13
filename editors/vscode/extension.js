// The Plain extension: highlighting comes from the grammar; problems, hover (how a sentence was read)
// and completion come from the Plain language server, "plain lsp".
const vscode = require("vscode");
const { LanguageClient } = require("vscode-languageclient/node");

let client;

function activate(context) {
  const [command, ...args] = vscode.workspace.getConfiguration("plain").get("server");
  const cwd = vscode.workspace.workspaceFolders ? vscode.workspace.workspaceFolders[0].uri.fsPath : undefined;
  client = new LanguageClient("plain", "Plain", { command, args, options: { cwd } },
                              { documentSelector: [{ scheme: "file", language: "plain" }] });
  client.start();
  context.subscriptions.push({ dispose: () => client && client.stop() });
}

function deactivate() {
  return client ? client.stop() : undefined;
}

module.exports = { activate, deactivate };
