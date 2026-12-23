import CoreGraphics
import Foundation
import Testing
@testable import FreefallCore

/// Which windows count as password managers: FixtureApp windows listed under
/// the bundle ids and names of those apps, as CGWindowListCopyWindowInfo
/// reports them.
@Suite struct PasswordManagersTests {
    static func window(_ pid: Int32, _ owner: String, _ title: String = "", _ r: CGRect, onscreen: Bool = true) -> [String: Any] {
        [kCGWindowOwnerPID as String: NSNumber(value: pid), kCGWindowOwnerName as String: owner,
         kCGWindowName as String: title, kCGWindowIsOnscreen as String: onscreen,
         kCGWindowBounds as String: r.dictionaryRepresentation as NSDictionary]
    }

    @Test func knownAppsMatchByBundleIDOrName() {
        for (bundle, name) in [("com.1password.1password", "FixtureApp"), ("com.bitwarden.desktop", "FixtureApp"),
                               ("org.keepassxc.keepassxc", "FixtureApp"), ("com.apple.keychainaccess", "FixtureApp"),
                               ("com.apple.Passwords", "FixtureApp"), ("com.apple.SecurityAgent", "FixtureApp"),
                               ("ai.freefall.fixture", "1Password 7"), ("ai.freefall.fixture", "Dashlane"),
                               ("ai.freefall.fixture", "LastPass"), ("ai.freefall.fixture", "Proton Pass"),
                               ("ai.freefall.fixture", "KeePassXC"), ("ai.freefall.fixture", "Keychain Access"),
                               ("ai.freefall.fixture", "Passwords")] {
            #expect(PasswordManagers.matches(bundleID: bundle, appName: name, title: "FixtureApp"), "\(bundle) \(name)")
        }
        #expect(PasswordManagers.matches(bundleID: "com.apple.systempreferences", appName: "System Settings", title: "Passwords"))
        #expect(!PasswordManagers.matches(bundleID: "com.apple.systempreferences", appName: "System Settings", title: "Wi-Fi"))
        #expect(!PasswordManagers.matches(bundleID: "ai.freefall.fixture", appName: "FixtureApp", title: "Bitwarden"))
        #expect(!PasswordManagers.matches(bundleID: nil, appName: nil, title: nil))
    }

    @Test func rectsListOnlyOnScreenPasswordManagerWindows() {
        let vault = CGRect(x: 100, y: 80, width: 400, height: 300)
        let prompt = CGRect(x: 700, y: 200, width: 300, height: 180)
        let windows = [
            Self.window(10, "FixtureApp", "FixtureApp", CGRect(x: 0, y: 0, width: 800, height: 600)),
            Self.window(11, "FixtureApp", "Vault", vault),  // a FixtureApp run as 1Password (bundle id)
            Self.window(12, "Bitwarden", "", CGRect(x: 0, y: 0, width: 50, height: 50), onscreen: false),
            Self.window(13, "SecurityAgent", "", prompt),
        ]
        let bundles: [pid_t: String] = [10: "ai.freefall.fixture", 11: "com.1password.1password", 13: "com.apple.SecurityAgent"]
        #expect(PasswordManagers.rects(windows) { bundles[$0] } == [vault, prompt])
    }

    /// A window in front: layer 0, fully opaque, shared with capture.
    static func front(_ pid: Int32, _ r: CGRect, alpha: Double = 1, shared: Int = 1) -> [String: Any] {
        var w = window(pid, "FixtureApp", "FixtureApp", r)
        w[kCGWindowLayer as String] = NSNumber(value: 0)
        w[kCGWindowAlpha as String] = NSNumber(value: alpha)
        w[kCGWindowSharingState as String] = NSNumber(value: shared)
        return w
    }

    @Test func aVaultUnderAnotherWindowIsHiddenOnlyWhereItShows() {
        // Front to back: the FixtureApp window (a Private-mode target) over
        // the right part of a 1Password window. Windows that do not hide what
        // is behind them in the frame cover nothing: Freefall's own (left out
        // of capture), a translucent one and one not shared with capture.
        let vault = CGRect(x: 0, y: 0, width: 400, height: 300)
        let windows = [
            Self.front(99, CGRect(x: 0, y: 0, width: 100, height: 100)),  // Freefall itself
            Self.front(12, CGRect(x: 0, y: 200, width: 100, height: 100), alpha: 0.5),
            Self.front(13, CGRect(x: 100, y: 0, width: 50, height: 50), shared: 0),
            Self.front(10, CGRect(x: 200, y: 0, width: 600, height: 400)),
            Self.window(11, "FixtureApp", "Vault", vault),
        ]
        let bundles: [pid_t: String] = [11: "com.1password.1password"]
        #expect(PasswordManagers.rects(windows, me: 99) { bundles[$0] } == [CGRect(x: 0, y: 0, width: 200, height: 300)])
        // Covered whole: nothing to black out.
        let covered = [Self.front(10, CGRect(x: -10, y: -10, width: 500, height: 500)), Self.window(11, "FixtureApp", "Vault", vault)]
        #expect(PasswordManagers.rects(covered, me: 99) { bundles[$0] }.isEmpty)
    }

    @Test func visiblePartsLeaveOnlyWhatShows() {
        let r = CGRect(x: 0, y: 0, width: 100, height: 100), hole = CGRect(x: 40, y: 40, width: 20, height: 20)
        let parts = PasswordManagers.visibleParts(r, above: [hole])
        let area: CGFloat = parts.map { $0.width * $0.height }.reduce(0, +)
        let expected: CGFloat = 100 * 100 - 20 * 20
        #expect(area == expected)
        #expect(parts.allSatisfy { $0.intersection(hole).isEmpty })
    }
}
