import SwiftUI

@main
struct WorkoutCompanionApp: App {
    @StateObject private var app = AppModel()

    var body: some Scene {
        WindowGroup {
#if DEBUG
            if let screen = UserDefaults.standard.string(forKey: "previewScreen") {
                PreviewScreen(name: screen)
            } else {
                RootView().environmentObject(app).task { app.learnGymWords() }
            }
#else
            RootView().environmentObject(app).task { app.learnGymWords() }
#endif
        }
    }
}
