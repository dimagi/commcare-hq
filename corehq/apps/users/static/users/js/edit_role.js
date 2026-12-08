import _ from "underscore";
import "commcarehq";
import "hqwebapp/js/htmx_base";
import initialPageData from "hqwebapp/js/initial_page_data";
import toggles from "hqwebapp/js/toggles";
import privileges from "hqwebapp/js/privileges";
import Alpine from "alpinejs";
import collapse from '@alpinejs/collapse';

const removeItem = (array, item) => {
    const index = array.indexOf(item);
    if (index > -1) {
        array.splice(index, 1);
    }
};

const [NONE, ALL, SELECTED] = ["none", "all", "selected"];

const createNoneAllSelectedPermissionModel = (args) => {
    const {
        text,
        listHeading,
        showAlreadyConfiguredWarning = false,
        permissionObj,
        accessKey,
        listKey,
        listChoices,
    } = args;

    const handler = {
        id: accessKey,
        text: text,
        listHeading: listHeading,
        showAlreadyConfiguredWarning: showAlreadyConfiguredWarning,
        state: NONE,
        specificCache: [],

        get selection() {
            return this.state;
        },

        set selection(value) {
            this.state = value;
            if (value === ALL) {
                permissionObj[accessKey] = true;
                permissionObj[listKey] = [];
            } else if (value === NONE) {
                permissionObj[accessKey] = false;
                permissionObj[listKey] = [];
            } else {
                permissionObj[accessKey] = false;
                permissionObj[listKey] = [...this.specificCache];
            }
        },

        get showItems() {
            return this.selection === SELECTED;
        },

        get hasError() {
            const list = permissionObj[listKey];
            return list !== undefined && list.length === 0;
        },

        init() {
            if (permissionObj[accessKey]) {
                this.state = ALL;
            } else if (!permissionObj[listKey] || permissionObj[listKey].length === 0) {
                this.state = NONE;
            } else {
                this.state = SELECTED;
                this.specificCache = [...permissionObj[listKey]];
            }
        },
    };

    handler.specific = _.map(listChoices, (item) => ({
        slug: item._id || item.slug,
        name: item.name,
        get value() {
            const list = permissionObj[listKey] || [];
            return list.indexOf(this.slug) !== -1;
        },
        set value(checked) {
            if (checked) {
                permissionObj[listKey].push(this.slug);
                handler.specificCache.push(this.slug);
            } else {
                removeItem(permissionObj[listKey], this.slug);
                removeItem(handler.specificCache, this.slug);
            }
        },
    }));

    return handler;
};

/**
 * Creates a permission model for "all or selected" type permissions.
 *
 * This model manages permissions that can either apply to all items (via a boolean flag)
 * or to specific selected items (via a list of identifiers). When "all" is checked,
 * the specific list is cleared. When "all" is unchecked, the cached specific selections
 * are restored.
 *
 * @param {Object} args - Configuration object
 * @param {Object} args.permissionObj - The permission object to bind to (typically role.permissions or role)
 * @param {string} args.accessKey - Key in permissionObj for the boolean "all" flag
 * @param {string} args.listKey - Key in permissionObj for the array of specific item identifiers
 * @param {Array} args.listChoices - Available items that can be selected
 * @param {Function} args.getProperties - Function to extract/transform properties from a list choice item
 * @param {Function} args.getIdentifier - Function to get the unique identifier from a mapped item
 * @returns {Object} Model with `all` getter/setter, `specificCache`, and `specific` array with value getters/setters
 */
const createAllOrSelectedPermissionModel = (args) => {
    const {
        permissionObj,
        accessKey,
        listKey,
        listChoices,
        getProperties,
        getIdentifier,
    } = args;

    const model = {
        get all() {
            return permissionObj[accessKey];
        },
        set all(checked) {
            permissionObj[accessKey] = checked;
            if (checked) {
                permissionObj[listKey] = [];
            } else {
                permissionObj[listKey] = [...this.specificCache];
            }
        },
        specificCache: [...permissionObj[listKey]],
    };

    model.specific = _.map(listChoices, (sourceItem) => {
        const mappedItem = getProperties(sourceItem);
        const identifier = getIdentifier(mappedItem);
        return {
            ...mappedItem,
            get value() {
                return permissionObj[listKey].indexOf(identifier) !== -1;
            },
            set value(checked) {
                if (checked) {
                    permissionObj[listKey].push(identifier);
                    model.specificCache.push(identifier);
                } else {
                    removeItem(permissionObj[listKey], identifier);
                    removeItem(model.specificCache, identifier);
                }
            },
        };
    });

    return model;
};

Alpine.data('initRole', (roleJson) => {
    return {
        isDirty: false,
        role: roleJson,
        isSaving: false,
        roleError: '',
        savedMessage: '',
        get isNewRole() {
            return !this.role._id;
        },
        get canSave() {
            if (this.isSaving) {
                return false;
            }
            // A new role only needs a name; an existing one needs a change
            return this.isNewRole ? Boolean((this.role.name || '').trim()) : this.isDirty;
        },
        allowEdit: initialPageData.get("can_edit_roles"),
        accessAreas: [],
        erm: {},
        reports: [],
        get hasUnpermittedLocationRestriction() {
            return !initialPageData.get("can_restrict_access_by_location") && !this.role.permissions.access_all_locations;
        },
        get restrictRoleChecked() {
            return this.manageRoleAssignments.specific.some(role => role.value && !role.access_all_locations);
        },
        get unrestrictedButRestrictedRoleCanAssign() {
            return this.role.permissions.access_all_locations && this.restrictRoleChecked;
        },
        get cantAccessAllLocations() {
            return !this.hasUnpermittedLocationRestriction && !this.role.permissions.access_all_locations;
        },
        get canRestrictAccessByLocation() {
            return initialPageData.get("can_restrict_access_by_location");
        },
        get showRestrictedLocationRoleAssignmentWarning() {
            return this.role.permissions.access_all_locations && this.restrictRoleChecked;
        },
        linkedRoleUnlocked: false,
        get isEditable() {
            return initialPageData.get("can_edit_roles") && (!this.role.upstream_id || this.linkedRoleUnlocked);
        },
        landingPageChoices: initialPageData.get("landing_page_choices"),
        init() {
            const self = this;
            window.addEventListener('beforeunload', (event) => {
                if (self.isDirty && !self.isSaving) {
                    event.preventDefault();
                    event.returnValue = '';
                }
            });
            self.accessAreas = [
                {
                    showOption: true,
                    get editPermission() {
                        return self.role.permissions.edit_web_users;
                    },
                    set editPermission(value) {
                        self.role.permissions.edit_web_users = value;
                    },
                    get viewPermission() {
                        return self.role.permissions.view_web_users;
                    },
                    set viewPermission(value) {
                        self.role.permissions.view_web_users = value;
                    },
                    text: gettext("<strong>Web Users</strong> &mdash; invite new web users, manage account settings, remove membership"),
                    showEditCheckbox: true,
                    editCheckboxLabel: "edit-web-users-checkbox",
                    showViewCheckbox: true,
                    viewCheckboxLabel: "view-web-users-checkbox",
                    screenReaderEditAndViewText: gettext("Edit & View Mobile Workers"),
                    screenReaderViewOnlyText: gettext("View-Only Mobile Workers"),
                    showAllowCheckbox: false,
                    allowCheckboxText: null,
                    allowCheckboxId: null,
                    allowCheckboxPermission: null,
                },
                {
                    get showOption() {
                        return toggles.toggleEnabled("TABLEAU_USER_SYNCING") &&
                            (self.role.permissions.edit_web_users || self.role.permissions.view_web_users);
                    },
                    get editPermission() {
                        return self.role.permissions.edit_user_tableau_config;
                    },
                    set editPermission(value) {
                        self.role.permissions.edit_user_tableau_config = value;
                    },
                    get viewPermission() {
                        return self.role.permissions.view_user_tableau_config;
                    },
                    set viewPermission(value) {
                        self.role.permissions.view_user_tableau_config = value;
                    },
                    text: gettext("<strong>Manage Tableau Configuration</strong> &mdash; manage tableau configuration for web users"),
                    get showEditCheckbox() {
                        return self.role.permissions.edit_web_users;
                    },
                    editCheckboxLabel: "edit-user-tableau-config-checkbox",
                    showViewCheckbox: true,
                    viewCheckboxLabel: "view-user-tableau-config-checkbox",
                    screenReaderEditAndViewText: gettext("Edit & View tableau configuration for web users"),
                    screenReaderViewOnlyText: gettext("View-Only tableau configuration for web users"),
                    nestedPermissions: [],
                },
                {
                    showOption: true,
                    get editPermission() {
                        return self.role.permissions.edit_commcare_users;
                    },
                    set editPermission(value) {
                        self.role.permissions.edit_commcare_users = value;
                    },
                    get viewPermission() {
                        return self.role.permissions.view_commcare_users;
                    },
                    set viewPermission(value) {
                        self.role.permissions.view_commcare_users = value;
                    },
                    text: gettext("<strong>Mobile Workers</strong> &mdash; create new accounts, manage account settings, deactivate or delete mobile workers."),
                    showEditCheckbox: true,
                    editCheckboxLabel: "edit-commcare-users-checkbox",
                    showViewCheckbox: true,
                    viewCheckboxLabel: "view-commcare-users-checkbox",
                    screenReaderEditAndViewText: gettext("Edit & View Web Users"),
                    screenReaderViewOnlyText: gettext("View-Only Web Users"),
                    nestedPermissions: [],
                },
                {
                    get showOption() {
                        return self.role.permissions.access_all_locations;
                    },
                    get editPermission() {
                        return self.role.permissions.edit_groups;
                    },
                    set editPermission(value) {
                        self.role.permissions.edit_groups = value;
                    },
                    get viewPermission() {
                        return self.role.permissions.view_groups;
                    },
                    set viewPermission(value) {
                        self.role.permissions.view_groups = value;
                    },
                    text: gettext("<strong>Groups</strong> &mdash; manage groups of mobile workers"),
                    showEditCheckbox: true,
                    editCheckboxLabel: "edit-groups-checkbox",
                    showViewCheckbox: true,
                    viewCheckboxLabel: "view-groups-checkbox",
                    screenReaderEditAndViewText: gettext("Edit & View Groups"),
                    screenReaderViewOnlyText: gettext("View-Only Web Groups"),
                    nestedPermissions: [
                        {
                            show: true,
                            text: gettext("Allow changing group membership (requires edit groups)."),
                            id: "edit-users-groups-checkbox",
                            get permission() {
                                return self.role.permissions.edit_users_in_groups;
                            },
                            set permission(value) {
                                self.role.permissions.edit_users_in_groups = value;
                            },
                            get impliedEnabled() {
                                return self.role.permissions.edit_commcare_users;
                            },
                        },
                    ],
                },
                {
                    showOption: true,
                    get editPermission() {
                        return self.role.permissions.edit_locations;
                    },
                    set editPermission(value) {
                        self.role.permissions.edit_locations = value;
                    },
                    get viewPermission() {
                        return self.role.permissions.view_locations;
                    },
                    set viewPermission(value) {
                        self.role.permissions.view_locations = value;
                    },
                    text: gettext("<strong>Locations</strong> &mdash; manage locations in the Organization's Hierarchy"),
                    showEditCheckbox: true,
                    editCheckboxLabel: "edit-locations-checkbox",
                    showViewCheckbox: true,
                    viewCheckboxLabel: "view-locations-checkbox",
                    screenReaderEditAndViewText: gettext("Edit & View Locations"),
                    screenReaderViewOnlyText: gettext("View-Only Web Locations"),
                    nestedPermissions: [
                        {
                            show: true,
                            text: gettext("Allow changing workers at a location."),
                            id: "edit-users-locations-checkbox",
                            get permission() {
                                return self.role.permissions.edit_users_in_locations;
                            },
                            set permission(value) {
                                self.role.permissions.edit_users_in_locations = value;
                            },
                            get impliedEnabled() {
                                return self.role.permissions.edit_commcare_users;
                            },
                        },
                    ],
                },
                {
                    get showOption() {
                        return privileges.hasPrivilege('data_dictionary');
                    },
                    get editPermission() {
                        return self.role.permissions.edit_data_dict;
                    },
                    set editPermission(value) {
                        self.role.permissions.edit_data_dict = value;
                    },
                    get viewPermission() {
                        return self.role.permissions.view_data_dict;
                    },
                    set viewPermission(value) {
                        self.role.permissions.view_data_dict = value;
                    },
                    text: gettext("<strong>Data Dictionary</strong> &mdash; manage case properties within CommCare HQ"),
                    showEditCheckbox: true,
                    editCheckboxLabel: "edit-data-dict-checkbox",
                    showViewCheckbox: true,
                    viewCheckboxLabel: "view-data-dict-checkbox",
                    screenReaderEditAndViewText: gettext("Edit & View Data Dictionary"),
                    screenReaderViewOnlyText: gettext("View-Only Data Dictionary"),
                    nestedPermissions: [],
                },
                {
                    get showOption() {
                        return toggles.toggleEnabled("DOCUMENT_TEMPLATES");
                    },
                    get editPermission() {
                        return self.role.permissions.edit_document_templates;
                    },
                    set editPermission(value) {
                        self.role.permissions.edit_document_templates = value;
                    },
                    viewPermission: null,
                    text: gettext("<strong>Document Templates</strong> &mdash; manage document templates"),
                    showEditCheckbox: true,
                    editCheckboxLabel: "edit-document-templates-checkbox",
                    showViewCheckbox: false,
                    viewCheckboxLabel: "view-document-templates-checkbox",
                    screenReaderEditAndViewText: gettext("Edit & View Document Templates"),
                    screenReaderViewOnlyText: null,
                    nestedPermissions: [],
                },
                {
                    showOption: true,
                    get editPermission() {
                        return self.role.permissions.edit_data;
                    },
                    set editPermission(value) {
                        self.role.permissions.edit_data = value;
                    },
                    viewPermission: null,
                    text: gettext("<strong>Data</strong> &mdash; view, export, and edit form and case data, reassign cases"),
                    showEditCheckbox: true,
                    editCheckboxLabel: "edit-data-checkbox",
                    showViewCheckbox: false,
                    viewCheckboxLabel: "view-data-checkbox",
                    screenReaderEditAndViewText: gettext("Edit & View Data"),
                    screenReaderViewOnlyText: null,
                    nestedPermissions: [],
                },
                {
                    showOption: true,
                    get editPermission() {
                        return self.role.permissions.edit_messaging;
                    },
                    set editPermission(value) {
                        self.role.permissions.edit_messaging = value;
                    },
                    viewPermission: null,
                    text: gettext("<strong>Messaging</strong> &mdash; configure and send conditional alerts"),
                    showEditCheckbox: true,
                    editCheckboxLabel: "edit-messaging-checkbox",
                    showViewCheckbox: false,
                    viewCheckboxLabel: "view-messaging-checkbox",
                    screenReaderEditAndViewText: gettext("Access Messaging"),
                    screenReaderViewOnlyText: null,
                    nestedPermissions: [],
                },
                {
                    // Since disabling "Full Organization Access" automatically disables "Access APIs"
                    // and we never want "Access APIs" without "Full Organization Access",
                    // we hide "Access APIs" when "Full Organization Access" is disabled.
                    // If "Access APIs" is checked though, even if "Full Organization Access" isn't
                    // we always want to show it.
                    // One can no longer make this combination happen in the UI,
                    // but for the small number of existing roles that have this combination
                    // we want it to be displayed.
                    // Unchecking "Access APIs" in this situation will then make the option disappear.
                    get showOption() {
                        return self.role.permissions.access_all_locations || self.role.permissions.access_api;
                    },
                    get editPermission() {
                        return self.role.permissions.access_api;
                    },
                    set editPermission(value) {
                        self.role.permissions.access_api = value;
                    },
                    viewPermission: null,
                    text: gettext("<strong>Access APIs</strong> &mdash; use CommCare HQ APIs to read and update data. Specific APIs may require additional permissions."),
                    showEditCheckbox: true,
                    editCheckboxLabel: "edit-apis-checkbox",
                    showViewCheckbox: false,
                    viewCheckboxLabel: "view-apis-checkbox",
                    screenReaderEditAndViewText: gettext("Access APIs"),
                    screenReaderViewOnlyText: null,
                    nestedPermissions: [],
                },
                {
                    get showOption() {
                        return self.role.permissions.access_all_locations;
                    },
                    get editPermission() {
                        return self.role.permissions.edit_apps;
                    },
                    set editPermission(value) {
                        self.role.permissions.edit_apps = value;
                    },
                    get viewPermission() {
                        return self.role.permissions.view_apps;
                    },
                    set viewPermission(value) {
                        self.role.permissions.view_apps = value;
                    },
                    text: gettext("<strong>Applications</strong> &mdash; modify or view the structure and configuration of all applications."),
                    showEditCheckbox: true,
                    editCheckboxLabel: "edit-apps-checkbox",
                    showViewCheckbox: true,
                    viewCheckboxLabel: "view-apps-checkbox",
                    screenReaderEditAndViewText: gettext("Edit & View Apps"),
                    screenReaderViewOnlyText: gettext("View-Only Applications"),
                    nestedPermissions: [
                        {
                            get show() {
                                return privileges.hasPrivilege("locked_admin_questions");
                            },
                            text: gettext("Allow locking and unlocking questions in forms."),
                            id: "edit-locked-questions-checkbox",
                            get permission() {
                                return self.role.permissions.edit_locked_questions_in_apps;
                            },
                            set permission(value) {
                                self.role.permissions.edit_locked_questions_in_apps = value;
                            },
                            impliedEnabled: false,
                        },
                        {
                            get show() {
                                return (
                                    toggles.toggleEnabled("PUBLIC_WEBFORMS") &&
                                    privileges.hasPrivilege("public_webforms")
                                );
                            },
                            text: gettext("Allow creating and modifying public webforms."),
                            id: "edit-public-webforms-checkbox",
                            get permission() {
                                return self.role.permissions.edit_public_webforms;
                            },
                            set permission(value) {
                                self.role.permissions.edit_public_webforms = value;
                            },
                            impliedEnabled: false,
                        },
                    ],
                },
                {
                    get showOption() {
                        return self.role.permissions.access_all_locations;
                    },
                    editPermission: false,
                    get viewPermission() {
                        return self.role.permissions.view_roles;
                    },
                    set viewPermission(value) {
                        self.role.permissions.view_roles = value;
                    },
                    text: gettext("<strong>Roles &amp; Permissions</strong> &mdash; view web user and mobile worker roles &amp; permissions (only Admins can edit roles)"),
                    showEditCheckbox: false,
                    editCheckboxLabel: "edit-roles-checkbox",
                    showViewCheckbox: true,
                    viewCheckboxLabel: "view-roles-checkbox",
                    screenReaderEditAndViewText: null,
                    screenReaderViewOnlyText: gettext("View Roles and Permissions"),
                    nestedPermissions: [],
                },
                {
                    get showOption() {
                        return initialPageData.get("data_file_download_enabled");
                    },
                    get editPermission() {
                        return self.role.permissions.edit_file_dropzone;
                    },
                    set editPermission(value) {
                        self.role.permissions.edit_file_dropzone = value;
                    },
                    get viewPermission() {
                        return self.role.permissions.view_file_dropzone;
                    },
                    set viewPermission(value) {
                        self.role.permissions.view_file_dropzone = value;
                    },
                    text: gettext("<strong>Dropzone</strong> &mdash; Upload and download files from the file Dropzone"),
                    showEditCheckbox: true,
                    editCheckboxLabel: "edit-dropzone-checkbox",
                    showViewCheckbox: true,
                    viewCheckboxLabel: "view-dropzone-checkbox",
                    screenReaderEditAndViewText: gettext("Edit & Download files from the Dropzone "),
                    screenReaderViewOnlyText: gettext("View-Only Dropzone"),
                    nestedPermissions: [],
                },
                {
                    get showOption() {
                        return initialPageData.get("export_ownership_enabled");
                    },
                    get editPermission() {
                        return self.role.permissions.edit_shared_exports;
                    },
                    set editPermission(value) {
                        self.role.permissions.edit_shared_exports = value;
                    },
                    viewPermission: null,
                    text: gettext("<strong>Manage Shared Exports</strong> &mdash; access and edit the content and structure of shared exports"),
                    showEditCheckbox: true,
                    editCheckboxLabel: "edit-shared-exports-checkbox",
                    showViewCheckbox: false,
                    viewCheckboxLabel: "view-shared-exports-checkbox",
                    screenReaderEditAndViewText: null,
                    screenReaderViewOnlyText: null,
                    nestedPermissions: [],
                },
                {
                    get showOption() {
                        return toggles.toggleEnabled("SUPERSET_ANALYTICS");
                    },
                    get editPermission() {
                        return self.role.permissions.edit_commcare_analytics;
                    },
                    set editPermission(value) {
                        self.role.permissions.edit_commcare_analytics = value;
                    },
                    get viewPermission() {
                        return self.role.permissions.view_commcare_analytics;
                    },
                    set viewPermission(value) {
                        self.role.permissions.view_commcare_analytics = value;
                    },
                    text: gettext("<strong>CommCare Analytics</strong> &mdash; manage CommCare Analytics associated with this project"),
                    showEditCheckbox: true,
                    editCheckboxLabel: "edit-commcare-analytics-checkbox",
                    showViewCheckbox: true,
                    viewCheckboxLabel: "view-commcare-analytics-checkbox",
                    screenReaderEditAndViewText: gettext("Edit & View CommCare Analytics"),
                    screenReaderViewOnlyText: gettext("View-Only CommCare Analytics"),
                    nestedPermissions: [],
                },
            ]; // end accessAreas

            const linkedTitle = privileges.hasPrivilege('release_management') ?
                gettext("Enterprise Release Management") : gettext("Multi-Environment Release Management");

            self.erm = {
                title: linkedTitle,
                get visible() {
                    return privileges.hasPrivilege('release_management') ||
                        privileges.hasPrivilege('lite_release_management');
                },
                access_release_management: {
                    text: gettext('Linked Project Spaces'),
                    checkboxLabel: "erm-checkbox",
                    get checkboxPermission() {
                        return self.role.permissions.access_release_management;
                    },
                    set checkboxPermission(value) {
                        self.role.permissions.access_release_management = value;
                    },
                    checkboxText: gettext("Allow role to configure linked project spaces"),
                },
                edit_linked_configs: {
                    text: gettext("Linked Configurations"),
                    checkboxLabel: "erm-edit-linked-checkbox",
                    get checkboxPermission() {
                        return self.role.permissions.edit_linked_configurations;
                    },
                    set checkboxPermission(value) {
                        self.role.permissions.edit_linked_configurations = value;
                    },
                    checkboxText: gettext("Allow role to edit linked configurations on this project space"),
                },
            };

            self.reportPermissions = {
                get all() {
                    return self.role.permissions.view_reports;
                },
                set all(value) {
                    self.role.permissions.view_reports = value;
                },
                specific: _.map(initialPageData.get("report_list"), (report) => ({
                    path: report.path,
                    slug: report.slug,
                    name: report.name,
                    get value() {
                        return self.role.permissions.view_report_list.indexOf(report.path) !== -1;
                    },
                    set value(value) {
                        if (value) {
                            self.role.permissions.view_report_list.push(report.path);
                        } else {
                            const index = self.role.permissions.view_report_list.indexOf(report.path);
                            if (index > -1) {
                                self.role.permissions.view_report_list.splice(index, 1);
                            }
                        }
                    },
                })),
            };

            self.tableauPermissions = {
                get all() {
                    return self.role.permissions.view_tableau;
                },
                set all(value) {
                    self.role.permissions.view_tableau = value;
                },
                specific: _.map(initialPageData.get("tableau_list"), (viz) => ({
                    slug: String(viz.id),
                    name: viz.name,
                    get value() {
                        return self.role.permissions.view_tableau_list.indexOf(this.slug) !== -1;
                    },
                    set value(value) {
                        if (value) {
                            self.role.permissions.view_tableau_list.push(this.slug);
                        } else {
                            const index = self.role.permissions.view_tableau_list.indexOf(this.slug);
                            if (index > -1) {
                                self.role.permissions.view_tableau_list.splice(index, 1);
                            }
                        }
                    },
                })),
            };

            self.reports = [
                {
                    get visibilityRestraint() {
                        return self.role.permissions.access_all_locations;
                    },
                    text: gettext("Create and Edit Reports"),
                    checkboxLabel: "create-and-edit-reports-checkbox",
                    get checkboxPermission() {
                        return self.role.permissions.edit_reports;
                    },
                    set checkboxPermission(value) {
                        self.role.permissions.edit_reports = value;
                    },
                    checkboxText: gettext("Allow role to create and edit reports in report builder."),
                },
            ];
            if (toggles.toggleEnabled('USER_CONFIGURABLE_REPORTS')) {
                if (toggles.toggleEnabled('UCR_UPDATED_NAMING')) {
                    self.reports.push({
                        get visibilityRestraint() {
                            return self.role.permissions.access_all_locations;
                        },
                        text: gettext("Create and Edit Custom Web Reports"),
                        checkboxLabel: "create-and-edit-configurable-reports-checkbox",
                        get checkboxPermission() {
                            return self.role.permissions.edit_ucrs;
                        },
                        set checkboxPermission(value) {
                            self.role.permissions.edit_ucrs = value;
                        },
                        checkboxText: gettext("Allow role to create and edit custom web reports."),
                    });
                } else {
                    self.reports.push({
                        get visibilityRestraint() {
                            return self.role.permissions.access_all_locations;
                        },
                        text: gettext("Create and Edit Configurable Reports"),
                        checkboxLabel: "create-and-edit-configurable-reports-checkbox",
                        get checkboxPermission() {
                            return self.role.permissions.edit_ucrs;
                        },
                        set checkboxPermission(value) {
                            self.role.permissions.edit_ucrs = value;
                        },
                        checkboxText: gettext("Allow role to create and edit configurable reports."),
                    });
                }
            }
            const hasEmbeddedTableau = toggles.toggleEnabled("EMBEDDED_TABLEAU");
            self.reports.push({
                visibilityRestraint: true,
                text: hasEmbeddedTableau ? gettext("Access All CommCare Reports") : gettext("Access All Reports"),
                checkboxLabel: "access-all-reports-checkbox",
                get checkboxPermission() {
                    return self.reportPermissions.all;
                },
                set checkboxPermission(value) {
                    self.reportPermissions.all = value;
                },
                checkboxText: hasEmbeddedTableau
                    ? gettext("Allow role to view all CommCare reports. Excludes embedded Tableau reports")
                    : gettext("Allow role to access all reports."),
            });

            self.reports.push({
                get visibilityRestraint() {
                    return self.reportPermissions.all || _.any(self.reportPermissions.specific, (p) => p.value);
                },
                text: gettext("Download and Email Reports"),
                checkboxLabel: "download-and-email-reports-checkbox",
                get checkboxPermission() {
                    return self.role.permissions.download_reports;
                },
                set checkboxPermission(value) {
                    self.role.permissions.download_reports = value;
                },
                checkboxText: gettext("Allow role to download and email report data."),
            });
            if (toggles.toggleEnabled('EMBEDDED_TABLEAU')) {
                self.reports.push({
                    visibilityRestraint: true,
                    text: gettext("Access All Tableau Reports"),
                    checkboxLabel: "view-tableau-checkbox",
                    get checkboxPermission() {
                        return self.tableauPermissions.all;
                    },
                    set checkboxPermission(value) {
                        self.tableauPermissions.all = value;
                    },
                    checkboxText: gettext("Allow role to access all embedded Tableau reports."),
                });
            }

            self.webAppsPermissions = createNoneAllSelectedPermissionModel({
                text: gettext("Use Web Apps for online data entry"),
                listHeading: gettext("Select which web apps..."),
                showAlreadyConfiguredWarning: initialPageData.get('has_restricted_application_access'),
                permissionObj: self.role.permissions,
                accessKey: 'access_web_apps',
                listKey: 'web_apps_list',
                listChoices: initialPageData.get("web_apps_choices"),
            });

            self.registryPermissions = [
                createNoneAllSelectedPermissionModel({
                    text: gettext("Manage Registries"),
                    listHeading: gettext("Select which registries the role can manage:"),
                    permissionObj: self.role.permissions,
                    accessKey: 'manage_data_registry',
                    listKey: 'manage_data_registry_list',
                    listChoices: initialPageData.get("data_registry_choices"),
                }),
                createNoneAllSelectedPermissionModel({
                    text: gettext("View Registry Data"),
                    listHeading: gettext("Select which registry data the role can view:"),
                    permissionObj: self.role.permissions,
                    accessKey: 'view_data_registry_contents',
                    listKey: 'view_data_registry_contents_list',
                    listChoices: initialPageData.get("data_registry_choices"),
                }),
            ];

            self.commcareAnalyticsRoles = createAllOrSelectedPermissionModel({
                permissionObj: self.role.permissions,
                accessKey: 'commcare_analytics_roles',
                listKey: 'commcare_analytics_roles_list',
                listChoices: initialPageData.get('commcare_analytics_roles'),
                getProperties: (role) => ({
                    name: role.name,
                    slug: role.slug,
                }),
                getIdentifier: (item) => item.slug,
            });

            self.manageRoleAssignments = createAllOrSelectedPermissionModel({
                permissionObj: self.role,
                accessKey: 'is_non_admin_editable',
                listKey: 'assignable_by',
                listChoices: initialPageData.get("non_admin_roles"),
                getProperties: (role) => ({
                    path: role._id,
                    name: role.name,
                    access_all_locations: role.permissions.access_all_locations,
                }),
                getIdentifier: (item) => item.path,
            });

            self.profilePermissions = createAllOrSelectedPermissionModel({
                permissionObj: self.role.permissions,
                accessKey: 'edit_user_profile',
                listKey: 'edit_user_profile_list',
                listChoices: initialPageData.get('profile_list'),
                getProperties: (profile) => ({
                    name: profile.name,
                    slug: String(profile.id),
                }),
                getIdentifier: (item) => item.slug,
            });

            self.toggleLinkedRoleLock = () => {
                self.linkedRoleUnlocked = !self.linkedRoleUnlocked;
            };

            self.saveRole = () => {
                self.isSaving = true;
                self.roleError = '';
                const isNewRole = self.isNewRole;
                const url = isNewRole
                    ? initialPageData.reverse("create_user_role")
                    : initialPageData.reverse("update_user_role", self.role._id);
                $.ajax({
                    method: 'POST',
                    url: url,
                    data: JSON.stringify(self.role, null, 2),
                    dataType: 'json',
                    success: (response) => {
                        if (isNewRole && response._id) {
                            // Creating is done: return to the list, which shows a
                            // success message and highlights the new role
                            self.isDirty = false;
                            window.location.href = initialPageData.reverse("roles_and_permissions") +
                                "#role-" + response._id;
                        } else {
                            setTimeout(() => {
                                self.isSaving = false;
                                self.isDirty = false;
                                const savedAt = new Date().toLocaleTimeString([], {
                                    hour: 'numeric',
                                    minute: '2-digit',
                                });
                                self.savedMessage = _.template(gettext("Changes saved at <%- time %>"))({
                                    time: savedAt,
                                });
                            }, 500);
                        }
                    },
                    error: (response) => {
                        self.isSaving = false;
                        let message = gettext("An error occurred, please try again.");
                        if (response.responseJSON && response.responseJSON.message) {
                            message = response.responseJSON.message;
                        }
                        self.roleError = message;
                    },
                });
            };
        }, // end init
    };
});

Alpine.plugin(collapse);
Alpine.start();
