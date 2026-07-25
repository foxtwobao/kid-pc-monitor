import Foundation

func argument(after name: String, in arguments: [String]) -> String? {
    guard let index = arguments.firstIndex(of: name), arguments.indices.contains(index + 1) else { return nil }
    return arguments[index + 1]
}

let arguments = Array(CommandLine.arguments.dropFirst())
guard let command = arguments.first else {
    fputs("usage: kidpc-monitor <agent|helper|install|uninstall|version>\n", stderr)
    exit(2)
}

do {
    switch command {
    case "agent":
        let seconds = argument(after: "--poll-seconds", in: arguments).flatMap(Int.init) ?? 5
        try await AgentRuntime.run(pollSeconds: seconds)
    case "helper":
        let file = argument(after: "--command-file", in: arguments).map(URL.init(fileURLWithPath:)) ?? Paths.helperCommands
        try await HelperRuntime.run(commandFile: file)
    case "install":
        guard let parentURL = argument(after: "--parent-url", in: arguments),
              let token = argument(after: "--pairing-token", in: arguments) else {
            fputs("install requires --parent-url and --pairing-token\n", stderr)
            exit(2)
        }
        try await Installation.install(parentURL: parentURL, pairingToken: token)
    case "uninstall":
        guard let token = argument(after: "--token", in: arguments) else {
            fputs("uninstall requires --token\n", stderr)
            exit(2)
        }
        try Installation.uninstall(token: token)
    case "version", "--version":
        print(AgentRuntime.version)
    default:
        fputs("unknown command: \(command)\n", stderr)
        exit(2)
    }
} catch {
    fputs("kidpc-monitor: \(error)\n", stderr)
    exit(1)
}
