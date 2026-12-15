import AppKit
import Foundation
import SQLite3

struct RecorderStatus: Decodable {
    struct Transfer: Decodable {
        let bytes_received: Int?
        let total_bytes: Int?
        let percent: Double?
        let elapsed_seconds: Double?
        let eta_seconds: Double?
    }
    let state: String
    let connected: Bool?
    let label: String
    let transfer: Transfer?
    let checked_at: Double?

    static let checking = RecorderStatus(state: "checking", connected: nil, label: "Checking Work Archive…", transfer: nil, checked_at: nil)
    static let unavailable = RecorderStatus(state: "unknown", connected: nil, label: "Work Archive is unavailable", transfer: nil, checked_at: nil)
    var connection: String {
        switch connected {
        case true?: return "Connected"
        case false?: return "Not connected"
        case nil: return "Connection unknown"
        }
    }
    static func duration(_ seconds: Double) -> String {
        let seconds = Int(max(0, min(seconds, 3599999)).rounded())
        if seconds < 60 { return "\(seconds)s" }
        if seconds < 3600 { return "\(seconds / 60)m \(seconds % 60)s" }
        return "\(seconds / 3600)h \(seconds / 60 % 60)m"
    }
    var details: [String] {
        guard let transfer else {
            return state == "transferring" ? ["Syncing · progress unavailable"] : []
        }
        var lines: [String] = []
        if let percent = transfer.percent, percent.isFinite, (0...100).contains(percent) {
            lines.append("Copied: \(Int(percent.rounded(.down)))%")
        } else if let received = transfer.bytes_received {
            lines.append("Copied: \(ByteCountFormatter.string(fromByteCount: Int64(max(0, received)), countStyle: .file)) · total unknown")
        }
        if lines.isEmpty { lines.append("Syncing · progress unavailable") }
        if let eta = transfer.eta_seconds, eta.isFinite, eta >= 0 {
            lines.append("Time remaining: about \(Self.duration(eta))")
        }
        if let elapsed = transfer.elapsed_seconds, elapsed.isFinite, elapsed >= 0 {
            lines.append("Elapsed: \(Self.duration(elapsed))")
        }
        return lines
    }

    var color: NSColor {
        switch state {
        case "transferring": return .systemBlue
        case "connected": return .systemGreen
        case "disconnected": return .systemRed
        case "checking": return .systemOrange
        default: return .systemGray
        }
    }

    func icon() -> NSImage {
        // Fill the menu bar height so the necklace cord can run right into its top edge.
        let height = NSStatusBar.system.thickness
        return NSImage(size: NSSize(width: 21, height: height), flipped: false) { _ in
            NSColor.black.setStroke()
            NSColor.black.setFill()
            let cord = NSBezierPath()
            // The cord leaves the sides of the tab, two points below its top edge.
            cord.move(to: NSPoint(x: 6.6, y: 17.1))
            cord.curve(to: NSPoint(x: 3.6, y: height + 4),
                       controlPoint1: NSPoint(x: 4.7, y: 17.8),
                       controlPoint2: NSPoint(x: 4.0, y: height - 1))
            cord.move(to: NSPoint(x: 11.9, y: 17.1))
            cord.curve(to: NSPoint(x: 14.9, y: height + 4),
                       controlPoint1: NSPoint(x: 13.8, y: 17.8),
                       controlPoint2: NSPoint(x: 14.5, y: height - 1))
            cord.lineWidth = 1.35
            cord.stroke()

            let tab = NSBezierPath(roundedRect: NSRect(x: 6.25, y: 13.5, width: 6, height: 5.6),
                                   xRadius: 0.75, yRadius: 0.75)
            let body = NSBezierPath(ovalIn: NSRect(x: 2.25, y: 1.5, width: 14, height: 14))
            let button = NSBezierPath(roundedRect: NSRect(x: 14.25, y: 6.7, width: 3.6, height: 3.6),
                                      xRadius: 1, yRadius: 1)
            tab.fill()
            button.fill()
            body.fill()

            // Silver microphone mesh, inset just below the top of the face.
            let grille = NSBezierPath()
            grille.move(to: NSPoint(x: 6.5, y: 11.7))
            grille.curve(to: NSPoint(x: 12, y: 11.7),
                         controlPoint1: NSPoint(x: 8, y: 13.3),
                         controlPoint2: NSPoint(x: 10.5, y: 13.3))
            NSColor(white: 0.71, alpha: 1).setStroke()
            grille.lineCapStyle = .round
            grille.lineWidth = 1.05
            grille.stroke()
            self.color.setFill()
            NSBezierPath(ovalIn: NSRect(x: 7.95, y: 8.6, width: 2.6, height: 2.6)).fill()
            return true
        }
    }
}

struct LegacyRecorderStatus {
    private struct Check: Decodable {
        let time: Double
        let ok: Bool
        let message: String
    }

    static func read() -> RecorderStatus? {
        let directory = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/WorkArchive Open", isDirectory: true)
        var db: OpaquePointer?
        let opened = sqlite3_open_v2(directory.appendingPathComponent("library.sqlite").path, &db,
                                     SQLITE_OPEN_READONLY, nil)
        defer { if let db { sqlite3_close(db) } }
        guard opened == SQLITE_OK, let db else { return nil }
        sqlite3_busy_timeout(db, 75)
        let sql = """
            SELECT (SELECT value FROM state WHERE key='bluetooth'),
                   EXISTS(SELECT 1 FROM state WHERE key='auto_ble' AND value NOT IN ('null','false','""')),
                   EXISTS(SELECT 1 FROM state WHERE key='verified_device' AND value NOT IN ('null','false','""'))
            """
        var stmt: OpaquePointer?
        defer { if let stmt { sqlite3_finalize(stmt) } }
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK,
              let stmt, sqlite3_step(stmt) == SQLITE_ROW else { return nil }
        let automatic = sqlite3_column_int(stmt, 1) != 0
        let linked = sqlite3_column_int(stmt, 2) != 0
        let checked: Check? = sqlite3_column_text(stmt, 0).flatMap {
            let count = Int(sqlite3_column_bytes(stmt, 0))
            return count <= 4096 ? try? JSONDecoder().decode(Check.self, from: Data(bytes: $0, count: count)) : nil
        }
        let fd = open(directory.appendingPathComponent("recorder.lock").path, O_RDONLY | O_NOFOLLOW)
        var active = false
        if fd >= 0 {
            if flock(fd, LOCK_SH | LOCK_NB) == 0 { _ = flock(fd, LOCK_UN) } else { active = errno == EWOULDBLOCK }
            close(fd)
        }
        let age = checked.map { Date().timeIntervalSince1970 - $0.time } ?? .infinity
        let message = checked?.message.lowercased() ?? ""
        func status(_ state: String, _ connected: Bool?, _ label: String, _ transfer: RecorderStatus.Transfer? = nil) -> RecorderStatus {
            RecorderStatus(state: state, connected: connected, label: label, transfer: transfer, checked_at: checked?.time)
        }
        if active, (-5..<100).contains(age), message.hasPrefix("copying ") {
            let percent = message.split(separator: " ").last
                .flatMap { $0.last == "%" ? Double($0.dropLast()) : nil }
                .flatMap { (0...100).contains($0) ? $0 : nil }
            return status("transferring", true, "Syncing recording", .init(bytes_received: nil, total_bytes: nil, percent: percent, elapsed_seconds: nil, eta_seconds: nil))
        }
        if active { return status("checking", nil, "Checking recorder") }
        if !linked { return status("unknown", nil, "Recorder not linked") }
        if !automatic { return status("idle", nil, "Sync paused") }
        if (-5..<125).contains(age), checked?.ok == false {
            if message.contains("recording in progress") || message.contains("recorder busy") {
                return status("idle", nil, "Recorder is recording")
            }
            if message.contains("unverified") { return status("unknown", nil, "Connection unverified") }
            return status("disconnected", false, message.contains("turn on bluetooth") ? "Bluetooth is off" : "Not connected")
        }
        if (-5..<125).contains(age), checked?.ok == true, !message.hasPrefix("copying ") {
            return status("idle", nil, "Ready · last check connected")
        }
        return status("unknown", nil, "No recent connection check")
    }
}

final class RecorderMenu: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let home = URL(string: "http://127.0.0.1:48722/")!
    private let statusBar = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private var timer: Timer?
    private var pending = false
    private let header = NSMenuItem(title: "Soundcore Work", action: nil, keyEquivalent: "")
    private let connection = NSMenuItem()
    private let label = NSMenuItem()
    private let detail = [NSMenuItem(), NSMenuItem(), NSMenuItem()]
    private let menu = NSMenu()
    private lazy var session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 2
        config.timeoutIntervalForResource = 3
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        return URLSession(configuration: config, delegate: LocalOnly(), delegateQueue: nil)
    }()

    final class LocalOnly: NSObject, URLSessionTaskDelegate {
        func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
            completionHandler(nil)
        }
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        menu.delegate = self
        [header, connection, label].forEach(menu.addItem)
        detail.forEach(menu.addItem)
        menu.addItem(.separator())
        let open = NSMenuItem(title: "Open Work Archive", action: #selector(openArchive), keyEquivalent: "")
        open.target = self
        menu.addItem(open)
        let quit = NSMenuItem(title: "Quit Work Archive Open Status", action: #selector(quitApp), keyEquivalent: "q")
        quit.target = self
        menu.addItem(quit)
        statusBar.menu = menu
        update(.checking)
        refresh()
        timer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in self?.refresh() }
        if let timer { RunLoop.main.add(timer, forMode: .common) }
    }

    func menuWillOpen(_ menu: NSMenu) { refresh() }

    @objc func openArchive() { NSWorkspace.shared.open(URL(string: "#recorder-status", relativeTo: home)!.absoluteURL) }
    @objc func quitApp() { NSApp.terminate(nil) }

    private func update(_ status: RecorderStatus) {
        statusBar.button?.image = status.icon()
        statusBar.button?.setAccessibilityLabel("Soundcore Work: \(status.connection), \(status.label)")
        statusBar.button?.toolTip = "Soundcore Work: \(status.connection), \(status.label)"
        connection.title = status.connection
        label.title = status.label
        label.isHidden = status.label.isEmpty || status.label.caseInsensitiveCompare(status.connection) == .orderedSame
        let lines = status.details
        for (i, item) in detail.enumerated() {
            item.isHidden = i >= lines.count
            if i < lines.count { item.title = lines[i] }
        }
        menu.update()
    }

    private func refresh() {
        guard !pending else { return }
        pending = true
        let url = home.appendingPathComponent("api/recorder-status")
        session.dataTask(with: url) { [weak self] data, response, _ in
            let result: RecorderStatus
            if let data, data.count < 65536, (response as? HTTPURLResponse)?.statusCode == 200,
               let status = try? JSONDecoder().decode(RecorderStatus.self, from: data) {
                result = status
            } else if (response as? HTTPURLResponse)?.statusCode == 404 {
                result = LegacyRecorderStatus.read() ?? .unavailable
            } else {
                result = .unavailable
            }
            DispatchQueue.main.async { [weak self] in
                self?.pending = false
                self?.update(result)
            }
        }.resume()
    }
}

if CommandLine.arguments.contains("--inspect-legacy-status") {
    if let status = LegacyRecorderStatus.read() {
        print(([status.connection, status.label] + status.details).joined(separator: "\n"))
    } else {
        print("No Work Archive legacy recorder status")
        exit(1)
    }
} else if CommandLine.arguments.contains("--self-test") {
    let sample = Data(#"{"state":"transferring","connected":true,"label":"Syncing","transfer":{"bytes_received":500,"total_bytes":1000,"percent":50,"elapsed_seconds":10,"eta_seconds":65},"checked_at":null}"#.utf8)
    let syncing = try JSONDecoder().decode(RecorderStatus.self, from: sample)
    precondition(syncing.connection == "Connected")
    precondition(syncing.details == ["Copied: 50%", "Time remaining: about 1m 5s", "Elapsed: 10s"])
    let unknown = Data(#"{"state":"transferring","connected":null,"label":"Syncing","transfer":{"bytes_received":500,"total_bytes":null,"percent":null,"elapsed_seconds":null,"eta_seconds":null},"checked_at":null}"#.utf8)
    let partial = try JSONDecoder().decode(RecorderStatus.self, from: unknown)
    precondition(partial.connection == "Connection unknown")
    precondition(partial.details.count == 1 && partial.details[0].contains("total unknown"))
    precondition(RecorderStatus.unavailable.details.isEmpty)
    _ = NSApplication.shared
    for state in ["transferring","connected","disconnected","checking","idle","unknown"] {
        let status = RecorderStatus(state: state, connected: nil, label: "", transfer: nil, checked_at: nil)
        let image = status.icon()
        precondition(image.tiffRepresentation != nil, "Unable to render \(state)")
    }
    print("Recorder status decoding, detail formatting, and icon rendering passed")
} else {
    let app = NSApplication.shared
    let delegate = RecorderMenu()
    app.delegate = delegate
    app.setActivationPolicy(.accessory)
    app.run()
}
