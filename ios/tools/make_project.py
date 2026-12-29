"""Writes the small Xcode project. Folders App/ and Tests/ are synchronized, so new files need no entry."""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1] / "WorkoutCompanion"


def uid(n):
    return f"C5{n:022d}"


PROJECT = uid(1)
APP, TESTS, TOUCH = uid(10), uid(20), uid(70)
MAIN, PRODUCTS, APP_DIR, TEST_DIR = uid(2), uid(3), uid(4), uid(5)
APP_PRODUCT, TEST_PRODUCT = uid(11), uid(21)
TOUCH_PRODUCT, TOUCH_DIR = uid(71), uid(6)
PHASES = {APP: (uid(12), uid(13), uid(14)), TESTS: (uid(22), uid(23), uid(24)), TOUCH: (uid(72), uid(73), uid(74))}
PROXY, DEPENDENCY = uid(30), uid(31)
TOUCH_PROXY, TOUCH_DEPENDENCY = uid(32), uid(33)
LISTS = {PROJECT: (uid(40), uid(41), uid(42)), APP: (uid(50), uid(51), uid(52)), TESTS: (uid(60), uid(61), uid(62)), TOUCH: (uid(80), uid(81), uid(82))}

BASE = {"IPHONEOS_DEPLOYMENT_TARGET": "17.4", "SDKROOT": "iphoneos", "SWIFT_VERSION": "5.0", "TARGETED_DEVICE_FAMILY": "1"}
DEBUG = {"SWIFT_ACTIVE_COMPILATION_CONDITIONS": "DEBUG", "ENABLE_TESTABILITY": "YES", "ONLY_ACTIVE_ARCH": "YES",
         "SWIFT_OPTIMIZATION_LEVEL": '"-Onone"', "GCC_OPTIMIZATION_LEVEL": "0"}
RELEASE = {"SWIFT_COMPILATION_MODE": "wholemodule"}
TARGET = {
    APP: {"INFOPLIST_FILE": "Info.plist", "GENERATE_INFOPLIST_FILE": "NO", "PRODUCT_BUNDLE_IDENTIFIER": "dev.ywc.companion",
          "PRODUCT_NAME": '"$(TARGET_NAME)"', "MARKETING_VERSION": "0.1", "CURRENT_PROJECT_VERSION": "1",
          "LD_RUNPATH_SEARCH_PATHS": '("$(inherited)", "@executable_path/Frameworks")'},
    TESTS: {"GENERATE_INFOPLIST_FILE": "YES", "PRODUCT_BUNDLE_IDENTIFIER": "dev.ywc.companion.tests",
            "PRODUCT_NAME": '"$(TARGET_NAME)"', "BUNDLE_LOADER": '"$(TEST_HOST)"',
            "TEST_HOST": '"$(BUILT_PRODUCTS_DIR)/WorkoutCompanion.app/$(BUNDLE_EXECUTABLE_FOLDER_PATH)/WorkoutCompanion"',
            "LD_RUNPATH_SEARCH_PATHS": '("$(inherited)", "@executable_path/Frameworks", "@loader_path/Frameworks")'},
    TOUCH: {"GENERATE_INFOPLIST_FILE": "YES", "PRODUCT_BUNDLE_IDENTIFIER": "dev.ywc.companion.uitests",
            "PRODUCT_NAME": '"$(TARGET_NAME)"', "TEST_TARGET_NAME": "WorkoutCompanion",
            "LD_RUNPATH_SEARCH_PATHS": '("$(inherited)", "@executable_path/Frameworks", "@loader_path/Frameworks")'},
}


def block(identifier, body):
    return f"\t\t{identifier} = {{{body}}};\n"


def settings(values):
    return " ".join(f"{k} = {v};" for k, v in values.items())


def project():
    objects = ""
    objects += block(APP_PRODUCT, "isa = PBXFileReference; explicitFileType = wrapper.application; includeInIndex = 0; path = WorkoutCompanion.app; sourceTree = BUILT_PRODUCTS_DIR;")
    objects += block(TEST_PRODUCT, "isa = PBXFileReference; explicitFileType = wrapper.cfbundle; includeInIndex = 0; path = WorkoutCompanionTests.xctest; sourceTree = BUILT_PRODUCTS_DIR;")
    objects += block(APP_DIR, 'isa = PBXFileSystemSynchronizedRootGroup; path = App; sourceTree = "<group>";')
    objects += block(TEST_DIR, 'isa = PBXFileSystemSynchronizedRootGroup; path = Tests; sourceTree = "<group>";')
    objects += block(TOUCH_PRODUCT, "isa = PBXFileReference; explicitFileType = wrapper.cfbundle; includeInIndex = 0; path = WorkoutCompanionUITests.xctest; sourceTree = BUILT_PRODUCTS_DIR;")
    objects += block(TOUCH_DIR, 'isa = PBXFileSystemSynchronizedRootGroup; path = UITests; sourceTree = "<group>";')
    objects += block(MAIN, f'isa = PBXGroup; children = ({APP_DIR}, {TEST_DIR}, {TOUCH_DIR}, {PRODUCTS}); sourceTree = "<group>";')
    objects += block(PRODUCTS, f'isa = PBXGroup; children = ({APP_PRODUCT}, {TEST_PRODUCT}, {TOUCH_PRODUCT}); name = Products; sourceTree = "<group>";')
    for target, name, folder, product, kind in ((APP, "WorkoutCompanion", APP_DIR, APP_PRODUCT, "com.apple.product-type.application"),
                                                (TESTS, "WorkoutCompanionTests", TEST_DIR, TEST_PRODUCT, "com.apple.product-type.bundle.unit-test"),
                                                (TOUCH, "WorkoutCompanionUITests", TOUCH_DIR, TOUCH_PRODUCT, "com.apple.product-type.bundle.ui-testing")):
        sources, frameworks, resources = PHASES[target]
        for phase, isa in ((sources, "PBXSourcesBuildPhase"), (frameworks, "PBXFrameworksBuildPhase"), (resources, "PBXResourcesBuildPhase")):
            objects += block(phase, f"isa = {isa}; buildActionMask = 2147483647; files = (); runOnlyForDeploymentPostprocessing = 0;")
        depends = {TESTS: DEPENDENCY, TOUCH: TOUCH_DEPENDENCY}.get(target, "")
        objects += block(target, f"isa = PBXNativeTarget; buildConfigurationList = {LISTS[target][0]}; buildPhases = ({sources}, {frameworks}, {resources}); "
                                 f"buildRules = (); dependencies = ({depends}); fileSystemSynchronizedGroups = ({folder}); name = {name}; "
                                 f'productName = {name}; productReference = {product}; productType = "{kind}";')
    for proxy, dependency in ((PROXY, DEPENDENCY), (TOUCH_PROXY, TOUCH_DEPENDENCY)):
        objects += block(proxy, f"isa = PBXContainerItemProxy; containerPortal = {PROJECT}; proxyType = 1; remoteGlobalIDString = {APP}; remoteInfo = WorkoutCompanion;")
        objects += block(dependency, f"isa = PBXTargetDependency; target = {APP}; targetProxy = {proxy};")
    objects += block(PROJECT, f"isa = PBXProject; attributes = {{BuildIndependentTargetsInParallel = 1; }}; buildConfigurationList = {LISTS[PROJECT][0]}; "
                              f"developmentRegion = en; hasScannedForEncodings = 0; knownRegions = (en, Base); mainGroup = {MAIN}; "
                              f'productRefGroup = {PRODUCTS}; projectDirPath = ""; projectRoot = ""; targets = ({APP}, {TESTS}, {TOUCH});')
    for owner, (lst, debug, release) in LISTS.items():
        for config, name, extra in ((debug, "Debug", DEBUG), (release, "Release", RELEASE)):
            values = {**BASE, **extra} if owner == PROJECT else TARGET[owner]
            objects += block(config, f"isa = XCBuildConfiguration; buildSettings = {{{settings(values)}}}; name = {name};")
        objects += block(lst, f"isa = XCConfigurationList; buildConfigurations = ({debug}, {release}); defaultConfigurationIsVisible = 0; defaultConfigurationName = Release;")
    return ("// !$*UTF8*$!\n{\n\tarchiveVersion = 1;\n\tclasses = {};\n\tobjectVersion = 77;\n\tobjects = {\n"
            f"{objects}\t}};\n\trootObject = {PROJECT};\n}}\n")


def reference(target, name, product):
    return (f'<BuildableReference BuildableIdentifier="primary" BlueprintIdentifier="{target}" BuildableName="{product}" '
            f'BlueprintName="{name}" ReferencedContainer="container:WorkoutCompanion.xcodeproj"/>')


def scheme(target=TESTS, name="WorkoutCompanionTests"):
    app = reference(APP, "WorkoutCompanion", "WorkoutCompanion.app")
    tests = reference(target, name, f"{name}.xctest")
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<Scheme LastUpgradeVersion="2660" version="1.7">
  <BuildAction parallelizeBuildables="YES" buildImplicitDependencies="YES">
    <BuildActionEntries>
      <BuildActionEntry buildForTesting="YES" buildForRunning="YES" buildForProfiling="YES" buildForArchiving="YES" buildForAnalyzing="YES">
        {app}
      </BuildActionEntry>
    </BuildActionEntries>
  </BuildAction>
  <TestAction buildConfiguration="Debug" shouldUseLaunchSchemeArgsEnv="YES">
    <Testables>
      <TestableReference skipped="NO">
        {tests}
      </TestableReference>
    </Testables>
  </TestAction>
  <LaunchAction buildConfiguration="Debug">
    <BuildableProductRunnable runnableDebuggingMode="0">
      {app}
    </BuildableProductRunnable>
  </LaunchAction>
  <ArchiveAction buildConfiguration="Release" revealArchiveInOrganizer="YES"/>
</Scheme>
'''


if __name__ == "__main__":
    folder = ROOT / "WorkoutCompanion.xcodeproj"
    (folder / "xcshareddata" / "xcschemes").mkdir(parents=True, exist_ok=True)
    (folder / "project.pbxproj").write_text(project(), "utf-8", newline="\n")
    (folder / "xcshareddata" / "xcschemes" / "WorkoutCompanion.xcscheme").write_text(scheme(), "utf-8", newline="\n")
    (folder / "xcshareddata" / "xcschemes" / "WorkoutCompanionUITests.xcscheme").write_text(scheme(TOUCH, "WorkoutCompanionUITests"), "utf-8", newline="\n")
    print("project written")
