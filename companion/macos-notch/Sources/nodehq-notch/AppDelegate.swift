import AppKit
import NodeHQNotchCore

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    private let store: TelemetryStore
    private var panelController: NotchPanelController?

    override init() {
        self.store = TelemetryStore(config: NotchConfig.load())
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        let controller = NotchPanelController(store: store)
        self.panelController = controller
        controller.show()
        store.startPolling()
    }

    func applicationWillTerminate(_ notification: Notification) {
        store.stopPolling()
        panelController?.close()
    }
}
