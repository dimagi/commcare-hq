import "commcarehq";
import Alpine from "alpinejs";
import initialPageData from "hqwebapp/js/initial_page_data";

Alpine.data("buildsMenu", () => {
    const buildConfig = initialPageData.get("build_config");
    const availableVersions = initialPageData.get("available_versions");
    const availableOnes = availableVersions.filter((v) => v[0] === "1");
    const availableTwos = availableVersions.filter((v) => v[0] === "2");
    // Like Knockout's options binding, fall back to the first option so the
    // model matches what the <select> displays.
    const defaultFor = (major, options) => {
        const match = buildConfig.defaults.find((d) => d.version[0] === major);
        return match ? match.version : (options[0] || "");
    };

    return {
        availableVersions: availableVersions,
        availableOnes: availableOnes,
        availableTwos: availableTwos,
        versions: buildConfig.menu.map((item) => ({
            version: item.build.version,
            label: item.label,
            superuser_only: item.superuser_only,
        })),
        defaultOne: defaultFor("1", availableOnes),
        defaultTwo: defaultFor("2", availableTwos),

        addVersion() {
            this.versions.push({
                version: availableVersions[0] || "",
                label: "",
                superuser_only: false,
            });
        },

        removeVersion(version) {
            this.versions = this.versions.filter((v) => v !== version);
        },

        serializeDoc() {
            const buildSpec = (version) => ({
                version: version,
                build_number: null,
                latest: true,
            });
            return JSON.stringify({
                ...buildConfig,
                menu: this.versions.map((v) => ({
                    superuser_only: v.superuser_only,
                    label: v.label,
                    build: buildSpec(v.version),
                })),
                defaults: [buildSpec(this.defaultOne), buildSpec(this.defaultTwo)],
            });
        },
    };
});

Alpine.start();
