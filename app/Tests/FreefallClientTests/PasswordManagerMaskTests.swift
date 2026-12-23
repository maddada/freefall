import CoreGraphics
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

/// Password manager windows are black in every frame, unless Settings turns
/// it off. The window is a FixtureApp-sized rect named like 1Password.
@Suite struct PasswordManagerMaskTests {
    static let area = SecureFieldMaskTests.area  // 80x60 pt at (-240, 40), 160x120 px
    static let vault = CGRect(x: -220, y: 45, width: 20, height: 12)

    func frame(hide: Bool) throws -> [UInt8] {
        var frames = [CapturedFrame]()
        var options = CaptureOptions()
        options.hidePasswordManagers = hide
        let capture = ScreenCapturer(options: options, clock: SessionClock()) { frames.append($0) }
        capture.secureFields = { _ in .mask([]) }
        capture.passwordManagerWindows = { [Self.vault] }
        capture.emit(try SecureFieldMaskTests.white(), width: 160, height: 120, changed: [], area: Self.area)
        return MaskTests.luma(try #require(frames.first).jpeg).px
    }

    @Test func passwordManagerWindowsAreBlackByDefault() throws {
        #expect(CaptureOptions().hidePasswordManagers)
        let px = try frame(hide: true)
        #expect(px[20 * 160 + 60] < 10)  // (-220, 45) pt -> (40, 10) px, 40x24 px
        #expect(px[96 * 160 + 60] > 240)  // the rest of the screen is untouched
    }

    @Test func turnedOffTheWindowIsSentAsItIs() throws {
        #expect(try frame(hide: false)[20 * 160 + 60] > 240)
    }

    @Test func aVaultThatClosedSinceTheLastReadIsStillHiddenInThisFrame() throws {
        // The list read for the last frame named the vault; it is gone from
        // the list read now, after the frame arrived. The frame may still show
        // it, so both lists are blacked out.
        var frames = [CapturedFrame]()
        let capture = ScreenCapturer(options: CaptureOptions(), clock: SessionClock()) { frames.append($0) }
        capture.secureFields = { _ in .mask([]) }
        var lists: [[CGRect]] = [[Self.vault], []]
        capture.passwordManagerWindows = { lists.removeFirst() }
        #expect(capture.hiddenWindows() == [Self.vault])
        capture.emit(try SecureFieldMaskTests.white(), width: 160, height: 120, changed: [], area: Self.area)
        #expect(MaskTests.luma(try #require(frames.first).jpeg).px[20 * 160 + 60] < 10)
    }
}
