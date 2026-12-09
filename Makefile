APP_NAME   := ShoppingList
PROJECT    := $(APP_NAME).xcodeproj
SCHEME     := $(APP_NAME)
BUILD_DIR  := build
SIM_APP    := $(BUILD_DIR)/Build/Products/Debug-iphonesimulator/$(APP_NAME).app
DEVICE_APP := $(BUILD_DIR)/Build/Products/Debug-iphoneos/$(APP_NAME).app

# Unit tests get their own simulator; the app runs on a different one. Override TEST_DESTINATION and
# UI_TEST_SIMULATOR (a UDID from `xcrun simctl list devices`) to match your machine.
TEST_DESTINATION  ?= platform=iOS Simulator,name=iPhone 16 (ShoppingList Unit Tests),OS=18.6,arch=arm64
RUN_SIMULATOR     ?= booted
UI_TEST_SIMULATOR ?= 39FA0880-282F-4166-A12D-EFB733DE72B3
DEVICE            ?=
# Extra xcodebuild build settings for `make build` / `make run`, e.g. a local server:
#   make run XCODEBUILD_ARGS="SERVER_BASE_URL_OVERRIDE=http://localhost:8080"
XCODEBUILD_ARGS   ?=

.PHONY: all gen build test run ui-test device mac open clean server-test server-run server-deploy

all: build

gen:
	xcodegen generate

build: gen
	set -o pipefail && xcodebuild -project $(PROJECT) -scheme $(SCHEME) -configuration Debug \
		-destination 'generic/platform=iOS Simulator' -derivedDataPath $(BUILD_DIR) $(XCODEBUILD_ARGS) build

test: gen
	set -o pipefail && xcodebuild -project $(PROJECT) -scheme $(SCHEME) \
		-destination '$(TEST_DESTINATION)' -derivedDataPath $(BUILD_DIR) test

# Installs and launches on RUN_SIMULATOR (a UDID, or "booted").
run: build
	xcrun simctl install $(RUN_SIMULATOR) $(SIM_APP)
	xcrun simctl launch $(RUN_SIMULATOR) $$(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' $(SIM_APP)/Info.plist)

# Maestro flows in .maestro/, on the dedicated UI-test simulator. The flows read the bundle id from APP_ID.
ui-test: build
	xcrun simctl boot $(UI_TEST_SIMULATOR) 2>/dev/null || true
	xcrun simctl install $(UI_TEST_SIMULATOR) $(SIM_APP)
	maestro --device $(UI_TEST_SIMULATOR) test \
		-e APP_ID=$$(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' $(SIM_APP)/Info.plist) .maestro

# Signed build on a real iPhone: make device DEVICE=<name or UDID from `xcrun devicectl list devices`>.
device: gen
	@test -n "$(DEVICE)" || { echo "Set DEVICE (see xcrun devicectl list devices)" >&2; exit 1; }
	set -o pipefail && xcodebuild -project $(PROJECT) -scheme $(SCHEME) -configuration Debug \
		-destination 'generic/platform=iOS' -derivedDataPath $(BUILD_DIR) -allowProvisioningUpdates build
	xcrun devicectl device install app --device $(DEVICE) $(DEVICE_APP)
	xcrun devicectl device process launch --device $(DEVICE) \
		$$(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' $(DEVICE_APP)/Info.plist)

# Mac Catalyst build, installed into /Applications.
MAC_APP = $(BUILD_DIR)/Build/Products/Debug-maccatalyst/$(SCHEME).app
mac: gen
	set -o pipefail && xcodebuild -project $(PROJECT) -scheme $(SCHEME) -configuration Debug \
		-destination 'platform=macOS,variant=Mac Catalyst' -derivedDataPath $(BUILD_DIR) -allowProvisioningUpdates build
	rm -rf "/Applications/Shopping List.app"
	cp -R $(MAC_APP) "/Applications/Shopping List.app"
	open "/Applications/Shopping List.app"

open: gen
	open $(PROJECT)

clean:
	rm -rf $(BUILD_DIR)

server-test:
	cd server && uv run pytest

server-run:
	cd server && DATA_DIR=./.data PUBLIC_BASE_URL=http://localhost:8080 DEV_EMAIL_LOG=true uv run shopping-server

# Optional: build and roll out the server image with your own deploy command, run from server/, e.g.
#   make server-deploy DEPLOY_CMD="docker compose -f docker-compose.local.yml up -d --build"
# The default wraps the maintainer's personal deploy script (not part of this repo).
DEPLOY_CMD ?= deploy-docker.sh shopping-list --redeploy

server-deploy:
	cd server && $(DEPLOY_CMD)
