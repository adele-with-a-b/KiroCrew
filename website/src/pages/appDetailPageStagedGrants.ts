/**
 * What an app's approved-grants set holds back, as the App Store detail page shows it.
 *
 * An update that widens a declared grant waits for the owner's approval on the
 * app's page: each family's entries outside the approved set are "staged". Pure,
 * and never imports the page.
 */
import type { AppInfo } from './appDetailPageTypes'
import { knownDesktopCapabilities } from '../components/appstore/desktopCapabilities'
import { knownBrowserVerbs } from '../components/appstore/browserVerbs'

/** The one `linkPreviewSessionKey` entry the owner approves (`SESSION_KEY_ENTRY` in `apps/link_preview_grants.py`). */
export const SESSION_KEY_GRANT = 'sessionKey:nav'
/** The one `linkPreviewAnswering` entry (`ANSWERING_ENTRY` in `apps/link_preview_answering_grants.py`). */
export const ANSWERING_GRANT = 'answering'

export function stagedGrantsOf(app: AppInfo | null) {
  // Declared api/events entries outside the approved set (`approvedGrants`) are
  // held back: the app runs without them until the owner approves them here.
  const stagedApi = app?.approvedGrants
    ? (app.manifest?.permissions?.api || []).filter(p => !(app.approvedGrants?.api || []).includes(p))
    : []
  const stagedEvents = app?.approvedGrants
    ? (app.manifest?.permissions?.events || []).filter(e => !(app.approvedGrants?.events || []).includes(e))
    : []
  // Link-preview hosts and text patterns an update widened wait the same way.
  const stagedLinkHosts = app?.linkPreviewGrant?.stagedHosts || []
  const stagedLinkPatterns = app?.linkPreviewGrant?.stagedTextPatterns || []
  const stagedFullUrl = app?.linkPreviewGrant?.stagedFullUrl === true
  const stagedSessionKey = app?.linkPreviewGrant?.stagedSessionKey === true
  const stagedAnswering = app?.linkPreviewGrant?.stagedAnswering === true
  // Message-action reach an update widened (the user role, markdown, a new action).
  const stagedMessageActions = app?.messageActionGrant?.staged || []
  const declaredMessageActions = (app?.manifest as { contributes?: { messageActions?: unknown } } | undefined)?.contributes?.messageActions
  // So do link-open hosts and whole URLs for opened links.
  const stagedOpenHosts = app?.linkOpenGrant?.stagedHosts || []
  const stagedOpenFullUrl = app?.linkOpenGrant?.stagedFullUrl === true
  // A composer button an update added waits the same way.
  const stagedComposerActions = app?.composerActionGrant?.staged || []
  // So does a docked session control an update let put text in the message box.
  const stagedSessionControlInserts = app?.sessionControlInsertGrant?.staged || []
  // Selection actions an update added or changed (a new source, more text, a new effect).
  const stagedSelection = app?.selectionActionGrant?.staged || []
  const declaredSelectionActions = (app?.manifest as { contributes?: { selectionActions?: unknown } } | undefined)?.contributes?.selectionActions
  // An update that added `permissions.workerAutoApprove` waits the same way.
  const stagedWorkerAutoApprove = app?.workerAutoApproveGrant?.staged === true
  const stagedUserSessionReach = app?.userSessionReachGrant?.staged || []
  const stagedDesktopCapabilities = knownDesktopCapabilities(app?.desktopCapabilitiesGrant?.staged)
  // Framed sites (`ui.frameSources`) an update or an edit added wait the same way.
  const stagedFrameSources = app?.frameSourcesGrant?.staged || []
  // Pages the app's own agent may browse unasked: an install never approves them.
  const stagedBrowserSites = app?.browserSitesGrant?.staged || []
  // Kiro operations an install did not show, or an update added.
  const stagedKiroOperations = app?.kiroOperationsGrant?.staged || []
  const stagedBrowserRecipes = app?.browserRecipesGrant?.staged || []
  // `permissions.browser` verbs: an install never approves them either.
  const stagedBrowser = knownBrowserVerbs(app?.browserGrant?.staged)
  // So does an update that added `permissions.openFiles`.
  const stagedOpenFiles = app?.openFilesGrant?.staged === true
  const hasStagedGrants = stagedApi.length + stagedEvents.length + stagedLinkHosts.length + stagedLinkPatterns.length + stagedMessageActions.length + stagedOpenHosts.length + stagedComposerActions.length + stagedSessionControlInserts.length + stagedSelection.length + stagedUserSessionReach.length + stagedDesktopCapabilities.length + stagedFrameSources.length + stagedBrowserSites.length + stagedKiroOperations.length + stagedBrowserRecipes.length + stagedBrowser.length > 0 || stagedFullUrl || stagedSessionKey || stagedAnswering || stagedOpenFullUrl || stagedWorkerAutoApprove || stagedOpenFiles
  // Only Kiro operations wait, and none was ever approved: this is the first approval
  // (an install approves none), not an update asking for more.
  const firstKiroApproval = stagedKiroOperations.length > 0 && !(app?.kiroOperationsGrant?.approved || []).length
    && stagedKiroOperations.length === stagedApi.length + stagedEvents.length + stagedLinkHosts.length + stagedLinkPatterns.length + stagedMessageActions.length + stagedOpenHosts.length + stagedComposerActions.length + stagedSessionControlInserts.length + stagedSelection.length + stagedUserSessionReach.length + stagedDesktopCapabilities.length + stagedFrameSources.length + stagedBrowserSites.length + stagedKiroOperations.length + stagedBrowserRecipes.length + stagedBrowser.length
    && !stagedFullUrl && !stagedSessionKey && !stagedAnswering && !stagedOpenFullUrl && !stagedWorkerAutoApprove && !stagedOpenFiles
  return {
    stagedApi, stagedEvents, stagedLinkHosts, stagedLinkPatterns, stagedFullUrl, stagedSessionKey, stagedAnswering,
    stagedMessageActions, declaredMessageActions, stagedOpenHosts, stagedOpenFullUrl,
    stagedComposerActions, stagedSessionControlInserts, stagedSelection, declaredSelectionActions, stagedWorkerAutoApprove,
    stagedUserSessionReach, stagedDesktopCapabilities, stagedFrameSources, stagedBrowserSites, stagedKiroOperations, stagedBrowserRecipes, stagedBrowser,
    stagedOpenFiles, hasStagedGrants, firstKiroApproval,
  }
}
