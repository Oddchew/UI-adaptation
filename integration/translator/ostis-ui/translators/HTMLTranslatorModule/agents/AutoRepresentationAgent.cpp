/*
 * This source file is part of an OSTIS project. For the latest info, see http://ostis.net
 * Distributed under the MIT License
 * (See accompanying file COPYING.MIT or copy at http://opensource.org/licenses/MIT)
 */

#include "AutoRepresentationAgent.hpp"

#include <exception>
#include <utility>

#include <sc-agents-common/utils/IteratorUtils.hpp>
#include <sc-memory/sc_action.hpp>
#include <sc-memory/sc_debug.hpp>
#include <sc-memory/sc_template.hpp>
#include <sc-memory/utils/sc_logger.hpp>

#include "keynodes/HTMLTranslatorKeynodes.hpp"

namespace htmlTranslationModule
{
namespace
{
constexpr auto DEBOUNCE_DELAY = std::chrono::milliseconds(350);
constexpr auto FINISHED_POLL_INTERVAL = std::chrono::milliseconds(10);
constexpr auto TRANSLATION_TIMEOUT = std::chrono::milliseconds(30000);

ScAddrUnorderedSet GetComponents(ScAgentContext & context, ScAddr const & interfaceNode)
{
  ScAddrUnorderedSet components;
  ScTemplate componentsTemplate;
  componentsTemplate.Quintuple(
      interfaceNode,
      ScType::VarCommonArc,
      "_component",
      ScType::VarPermPosArc,
      HTMLTranslatorKeynodes::nrel_ui_has_component);
  context.SearchByTemplate(
      componentsTemplate,
      [&](ScTemplateSearchResultItem const & item)
      {
        ScAddr component;
        item.Get("_component", component);
        components.insert(component);
      });
  return components;
}

ScAddrUnorderedSet GetProperties(ScAgentContext & context, ScAddr const & owner)
{
  ScAddrUnorderedSet properties;
  ScTemplate propertiesTemplate;
  propertiesTemplate.Triple("_property", ScType::VarPermPosArc, owner);
  propertiesTemplate.Quintuple(
      "_property",
      ScType::VarCommonArc,
      ScType::VarNodeLink,
      ScType::VarPermPosArc,
      HTMLTranslatorKeynodes::nrel_ui_value);
  context.SearchByTemplate(
      propertiesTemplate,
      [&](ScTemplateSearchResultItem const & item)
      {
        ScAddr property;
        item.Get("_property", property);
        properties.insert(property);
      });
  return properties;
}

bool HasRelation(ScAgentContext & context, ScAddr const & relation, ScAddr const & connector)
{
  ScTemplate relationTemplate;
  relationTemplate.Triple(relation, ScType::VarPermPosArc, connector);
  ScTemplateSearchResult result;
  context.SearchByTemplate(relationTemplate, result);
  return !result.IsEmpty();
}

bool IsAutomaticTranslationArc(
    ScAgentContext & context,
    ScAddr const & connector,
    ScAddr const & interfaceNode)
{
  if (!context.IsElement(connector))
    return false;

  if (HasRelation(context, HTMLTranslatorKeynodes::nrel_html_representation, connector))
    return true;

  auto const [source, target] = context.GetConnectorIncidentElements(connector);
  if (target != interfaceNode)
    return false;

  ScTemplate actionArgumentTemplate;
  actionArgumentTemplate.Triple(
      HTMLTranslatorKeynodes::action_translate_sc_to_html, ScType::VarPermPosArc, source);
  actionArgumentTemplate.Triple(ScKeynodes::rrel_1, ScType::VarPermPosArc, connector);
  ScTemplateSearchResult result;
  context.SearchByTemplate(actionArgumentTemplate, result);
  return !result.IsEmpty();
}
}  // namespace

AutoRepresentationController & AutoRepresentationController::Instance()
{
  static AutoRepresentationController controller;
  return controller;
}

void AutoRepresentationController::Start()
{
  std::lock_guard const lock(m_mutex);
  if (m_running)
    return;

  m_running = true;
  m_dirty = true;
  m_lastChange = Clock::now();
  m_worker = std::jthread(
      [this](std::stop_token const & stopToken)
      {
        Run(stopToken);
      });
}

void AutoRepresentationController::Stop()
{
  {
    std::lock_guard const lock(m_mutex);
    if (!m_running)
      return;
    m_running = false;
  }

  m_worker.request_stop();
  m_condition.notify_all();
  if (m_worker.joinable())
    m_worker.join();

  std::lock_guard const lock(m_mutex);
  m_subscriptions.clear();
  m_deferredConnectors.clear();
  m_interface = ScAddr::Empty;
  m_dirty = false;
  m_translating = false;
}

void AutoRepresentationController::RequestRefresh()
{
  {
    std::lock_guard const lock(m_mutex);
    if (!m_running)
      return;
    m_dirty = true;
    m_lastChange = Clock::now();
  }
  m_condition.notify_all();
}

void AutoRepresentationController::RequestTranslation(
    ScAddr const & interfaceNode,
    ScAddr const & connector)
{
  {
    std::lock_guard const lock(m_mutex);
    if (!m_running || interfaceNode != m_interface)
      return;

    if (m_translating && connector.IsValid())
    {
      m_deferredConnectors.push_back(connector);
      return;
    }

    m_dirty = true;
    m_lastChange = Clock::now();
  }
  m_condition.notify_all();
}

void AutoRepresentationController::Run(std::stop_token const & stopToken)
{
  while (!stopToken.stop_requested())
  {
    {
      std::unique_lock lock(m_mutex);
      m_condition.wait_for(
          lock,
          std::chrono::milliseconds(100),
          [&]
          {
            return m_dirty || stopToken.stop_requested();
          });
      if (stopToken.stop_requested())
        break;
      if (!m_dirty)
        continue;

      auto const quietTime = Clock::now() - m_lastChange;
      if (quietTime < DEBOUNCE_DELAY)
      {
        m_condition.wait_for(lock, DEBOUNCE_DELAY - quietTime);
        continue;
      }
      m_dirty = false;
    }

    try
    {
      RefreshSubscriptions();
      ScAddr const interfaceNode = GetActiveInterface();
      if (interfaceNode.IsValid())
        Translate(interfaceNode);
    }
    catch (utils::ScException const & e)
    {
      std::lock_guard const lock(m_mutex);
      m_translating = false;
      SC_LOG_ERROR("Automatic UI representation update failed: " << e.Description());
    }
    catch (std::exception const & e)
    {
      std::lock_guard const lock(m_mutex);
      m_translating = false;
      SC_LOG_ERROR("Automatic UI representation update failed: " << e.what());
    }
  }
}

ScAddr AutoRepresentationController::GetActiveInterface()
{
  ScAddr const activeInterface =
      utils::IteratorUtils::getAnyFromSet(&m_context, HTMLTranslatorKeynodes::concept_current_ostis_ui_model);
  return m_context.IsElement(activeInterface) ? activeInterface : ScAddr::Empty;
}

void AutoRepresentationController::SubscribeNode(ScAddr const & element, ScAddr const & interfaceNode)
{
  Subscribe<ScEventAfterGenerateOutgoingArc<ScType::ConstCommonArc>>(element, interfaceNode);
  Subscribe<ScEventBeforeEraseOutgoingArc<ScType::ConstCommonArc>>(element, interfaceNode);
  Subscribe<ScEventAfterGenerateIncomingArc<ScType::ConstPermPosArc>>(element, interfaceNode);
  Subscribe<ScEventBeforeEraseIncomingArc<ScType::ConstPermPosArc>>(element, interfaceNode);
  Subscribe<ScEventBeforeEraseElement>(element, interfaceNode);
}

void AutoRepresentationController::SubscribeValueLinks(ScAddr const & owner, ScAddr const & interfaceNode)
{
  for (ScAddr const & relation : {HTMLTranslatorKeynodes::nrel_ui_value, HTMLTranslatorKeynodes::nrel_ui_id})
  {
    ScTemplate valueTemplate;
    valueTemplate.Quintuple(
        owner,
        ScType::VarCommonArc,
        ScType::VarNodeLink >> "_value",
        ScType::VarPermPosArc,
        relation);
    m_context.SearchByTemplate(
        valueTemplate,
        [&](ScTemplateSearchResultItem const & item)
        {
          ScAddr valueLink;
          item.Get("_value", valueLink);
          Subscribe<ScEventBeforeChangeLinkContent>(valueLink, interfaceNode);
        });
  }
}

void AutoRepresentationController::RefreshSubscriptions()
{
  ScAddr const interfaceNode = GetActiveInterface();
  m_subscriptions.clear();

  {
    std::lock_guard const lock(m_mutex);
    m_interface = interfaceNode;
  }

  if (!interfaceNode.IsValid())
    return;

  SubscribeNode(interfaceNode, interfaceNode);
  SubscribeValueLinks(interfaceNode, interfaceNode);

  ScAddrUnorderedSet const components = GetComponents(m_context, interfaceNode);
  for (ScAddr const & component : components)
  {
    SubscribeNode(component, interfaceNode);
    SubscribeValueLinks(component, interfaceNode);

    for (ScAddr const & property : GetProperties(m_context, component))
    {
      SubscribeNode(property, interfaceNode);
      SubscribeValueLinks(property, interfaceNode);
    }
  }
}

void AutoRepresentationController::Translate(ScAddr const & interfaceNode)
{
  // The active model can be removed while the debounce timer is running.
  // Do not create an action argument with an expired sc-address: sc-memory
  // rejects such a connector before HTMLTranslatorAgent is even initiated.
  if (!m_context.IsElement(interfaceNode) || GetActiveInterface() != interfaceNode)
    return;

  {
    std::lock_guard const lock(m_mutex);
    if (!m_running || interfaceNode != m_interface)
      return;
    m_translating = true;
  }

  try
  {
    ScAction action = m_context.GenerateAction(HTMLTranslatorKeynodes::action_translate_sc_to_html);
    action.SetArguments(interfaceNode);
    action.Initiate();

    // The controller already owns a worker thread. Polling the action state
    // avoids adding another event subscription from that thread and preserves
    // the original HTMLTranslatorAgent initiation path with rrel_1.
    auto const deadline = Clock::now() + TRANSLATION_TIMEOUT;
    while (!action.IsFinished() && Clock::now() < deadline)
      std::this_thread::sleep_for(FINISHED_POLL_INTERVAL);

    if (!action.IsFinished())
      SC_LOG_ERROR("Automatic UI representation update timed out.");
    else if (!action.IsFinishedSuccessfully())
      SC_LOG_ERROR("Automatic UI representation update finished unsuccessfully.");
    else
      SC_LOG_INFO("Active UI representation updated automatically.");
  }
  catch (...)
  {
    std::lock_guard const lock(m_mutex);
    m_translating = false;
    m_deferredConnectors.clear();
    m_dirty = true;
    m_lastChange = Clock::now();
    throw;
  }

  std::vector<ScAddr> deferredConnectors;
  {
    std::lock_guard const lock(m_mutex);
    m_translating = false;
    deferredConnectors.swap(m_deferredConnectors);
  }

  bool hasExternalChanges = false;
  for (ScAddr const & connector : deferredConnectors)
  {
    if (!IsAutomaticTranslationArc(m_context, connector, interfaceNode))
    {
      hasExternalChanges = true;
      break;
    }
  }

  if (hasExternalChanges)
  {
    {
      std::lock_guard const lock(m_mutex);
      if (m_running && interfaceNode == m_interface)
      {
        m_dirty = true;
        m_lastChange = Clock::now();
      }
    }
    m_condition.notify_all();
  }
}

ScAddr AutoRepresentationAgent::GetEventSubscriptionElement() const
{
  // Resolve the keynode after sc-memory and the module keynodes are initialized.
  // Passing it as an SC_MODULE_REGISTER argument would capture address 0 during
  // static initialization and abort registration of the whole translator module.
  return HTMLTranslatorKeynodes::concept_current_ostis_ui_model;
}

ScAddr AutoRepresentationAgent::GetActionClass() const
{
  return HTMLTranslatorKeynodes::action_auto_translate_active_ui;
}

ScResult AutoRepresentationAgent::DoProgram(
    ScEventAfterGenerateOutgoingArc<ScType::ConstPermPosArc> const &,
    ScAction & action)
{
  AutoRepresentationController::Instance().RequestRefresh();
  return action.FinishSuccessfully();
}

ScAddr AutoRepresentationResetAgent::GetEventSubscriptionElement() const
{
  return HTMLTranslatorKeynodes::concept_current_ostis_ui_model;
}

ScAddr AutoRepresentationResetAgent::GetActionClass() const
{
  return HTMLTranslatorKeynodes::action_auto_translate_active_ui;
}

ScResult AutoRepresentationResetAgent::DoProgram(
    ScEventBeforeEraseOutgoingArc<ScType::ConstPermPosArc> const &,
    ScAction & action)
{
  AutoRepresentationController::Instance().RequestRefresh();
  return action.FinishSuccessfully();
}

}  // namespace htmlTranslationModule
