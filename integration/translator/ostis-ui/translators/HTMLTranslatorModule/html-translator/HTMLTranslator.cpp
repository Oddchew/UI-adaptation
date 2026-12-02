/*
 * This source file is part of an OSTIS project. For the latest info, see
 * http://ostis.net Distributed under the MIT License (See accompanying file
 * COPYING.MIT or copy at http://opensource.org/licenses/MIT)
 */

#include "HTMLTranslator.hpp"

#include <algorithm>
#include <cstddef>
#include <exception>
#include <stdexcept>
#include <string>
#include <format>
#include <mutex>
#include <set>
#include <unordered_map>
#include <unordered_set>
#include <utility>

#include <sc-agents-common/utils/IteratorUtils.hpp>
#include <sc-memory/sc_addr.hpp>
#include <sc-memory/sc_debug.hpp>
#include <sc-memory/sc_template.hpp>
#include <sc-memory/sc_type.hpp>
#include <sc-memory/utils/sc_logger.hpp>

#include "keynodes/HTMLTranslatorKeynodes.hpp"
#include "utils/AbstractUIModel.hpp"
#include "utils/ParameterRetriever.hpp"
#include "utils/HTMLTagMapper.hpp"

namespace htmlTranslationModule
{
namespace
{
std::string ReadInterfaceIdentifier(ScAgentContext & context, ScAddr const & interfaceNode)
{
  ScTemplate interfaceIdTemplate;
  interfaceIdTemplate.Quintuple(
      interfaceNode,
      ScType::VarCommonArc,
      ScType::VarNodeLink >> "_interface_id",
      ScType::VarPermPosArc,
      HTMLTranslatorKeynodes::nrel_ui_id);
  std::string identifier;
  context.SearchByTemplate(
      interfaceIdTemplate,
      [&](ScTemplateSearchResultItem const & item)
      {
        ScAddr link;
        item.Get("_interface_id", link);
        context.GetLinkContent(link, identifier);
      });
  return identifier;
}

std::string EscapeHTMLAttribute(std::string value)
{
  auto replaceAll = [&](std::string const & from, std::string const & to)
  {
    size_t position = 0;
    while ((position = value.find(from, position)) != std::string::npos)
    {
      value.replace(position, from.size(), to);
      position += to.size();
    }
  };
  replaceAll("&", "&amp;");
  replaceAll("\"", "&quot;");
  replaceAll("<", "&lt;");
  replaceAll(">", "&gt;");
  return value;
}

void ReplaceAll(std::string & value, std::string const & from, std::string const & to)
{
  size_t position = 0;
  while ((position = value.find(from, position)) != std::string::npos)
  {
    value.replace(position, from.size(), to);
    position += to.size();
  }
}
}  // namespace

ScAddr HTMLTranslator::TranslateSCToHTML(ScAgentContext & context, ScAddr const & interfaceNode)
{
  if (!context.IsElement(interfaceNode))
  {
    auto const message = std::format(
        "{}: given '{},{}' interface node is invalid.",
        className,
        interfaceNode.GetRealAddr().seg,
        interfaceNode.GetRealAddr().offset);
    SC_LOG_ERROR(message);
    throw std::runtime_error(message);
  }

  // Serialize publication (manual and automatic actions may overlap).
  static std::mutex translationMutex;
  std::lock_guard const translationLock(translationMutex);
  ScAddr answerHTMLLink;

  try
  {
    auto uiComponents = GetUIComponents(context, interfaceNode);
    auto uiLinks = GetUILinks(context, uiComponents);
    auto mappedUIComponents = GetMappedUIComponents(context, uiComponents);
    auto resolvedUILinks = ResolveUILinks(context, uiLinks, mappedUIComponents);
    auto resolvedUIComponents = ResolveUIComponents(std::move(mappedUIComponents));
    auto interfaceAbstractTree = BuildInterfaceAbstractTree(resolvedUILinks, resolvedUIComponents);
    auto html =
        BuildHTML(std::move(interfaceAbstractTree), std::move(resolvedUIComponents), std::move(resolvedUILinks));
    ReplaceAll(html, "__OSTIS_INTERFACE_ID__", EscapeHTMLAttribute(ReadInterfaceIdentifier(context, interfaceNode)));
    // Keep exactly one current representation. Search order is not a version
    // order; old installations may already have several representations.
    ScTemplate representationTemplate;
    representationTemplate.Quintuple(
        interfaceNode,
        ScType::VarCommonArc >> "_representation_arc",
        ScType::VarNodeLink >> "_representation_link",
        ScType::VarPermPosArc,
        HTMLTranslatorKeynodes::nrel_html_representation);
    std::vector<std::pair<ScAddr, ScAddr>> representations;
    context.SearchByTemplate(
        representationTemplate,
        [&](ScTemplateSearchResultItem const & item)
        {
          ScAddr arc, link;
          item.Get("_representation_arc", arc);
          item.Get("_representation_link", link);
          representations.emplace_back(arc, link);
        });
    answerHTMLLink = representations.empty() ? context.GenerateLink() : representations.front().second;
    context.SetLinkContent(answerHTMLLink, html);
    if (representations.empty())
    {
      ScAddr arc = context.GenerateConnector(ScType::ConstCommonArc, interfaceNode, answerHTMLLink);
      context.GenerateConnector(ScType::ConstPermPosArc, HTMLTranslatorKeynodes::nrel_html_representation, arc);
    }
    else
    {
      // Remove only obsolete interface connectors; retain links referenced by
      // previous action results. Subsequent translations update the live link.
      for (auto const & [arc, link] : representations)
        if (arc != representations.front().first && context.IsElement(arc))
          context.EraseElement(arc);
    }
  }
  catch (std::exception const & e)
  {
    auto const message = std::format("{}: caught exception while generating interface: {}", className, e.what());
    SC_LOG_ERROR(message);
    throw std::runtime_error(message);
  }


  if (!context.IsElement(answerHTMLLink))
  {
    auto const message = std::format("{}: given result link is invalid.", className);
    SC_LOG_ERROR(message);
    throw std::runtime_error(message);
  }
  return answerHTMLLink;
}

ScAddrUnorderedSet HTMLTranslator::GetUIComponents(ScAgentContext & context, ScAddr const & interfaceNode)
{
  ScAddrUnorderedSet uniqueUIComponents;
  constexpr auto uiComponentAlias = "_ui_component";
  ScTemplate uiComponentTemplate;
  //
  // interfaceNode = = = = = => _ui_component
  //                ^
  //                |
  //
  //                |
  //
  //                |
  //
  //       nrel_ui_has_component
  //
  uiComponentTemplate.Quintuple(
      interfaceNode,
      ScType::VarCommonArc,
      uiComponentAlias,
      ScType::VarPermPosArc,
      HTMLTranslatorKeynodes::nrel_ui_has_component);

  try
  {
    // collect component nodes
    context.SearchByTemplate(
        uiComponentTemplate,
        [&](ScTemplateSearchResultItem const & item)
        {
          ScAddr uiComponent;
          item.Get(uiComponentAlias, uiComponent);
          uniqueUIComponents.insert(std::move(uiComponent));
        });
  }
  catch (std::exception const & e)
  {
    auto const message = std::format("{}: search by template failed: {}.", className, e.what());
    SC_LOG_ERROR(message);
    throw std::runtime_error(message);
  }

  return uniqueUIComponents;
}

std::unordered_map<UILinkType, std::vector<std::pair<ScAddr, ScAddr>>> HTMLTranslator::GetUILinks(
    ScAgentContext & context,
    ScAddrUnorderedSet const & uiComponents)
{
  std::unordered_map<UILinkType, std::vector<std::pair<ScAddr, ScAddr>>> uiLinks;
  auto const & uiLinkMap = HTMLTagMapper::GetUILinkTypeByKeynodeClass();
  for (auto const & source : uiComponents)
  {
    for (auto const & linkType : HTMLTagMapper::ALL_UI_LINK_TYPES)
    {
      constexpr auto targetAlias = "_target";
      ScTemplate uiLinkTemplate;
      //
      // source = = = = = => _target
      //             ^
      //             |
      //
      //             |
      //
      //             |
      //
      //      nrel_ui_contains
      //
      auto const linkAddr = context.SearchElementBySystemIdentifier(linkType);
      uiLinkTemplate.Quintuple(source, ScType::VarCommonArc, targetAlias, ScType::VarPermPosArc, linkAddr);
      try
      {
        // collect component nodes
        context.SearchByTemplate(
            uiLinkTemplate,
            [&](ScTemplateSearchResultItem const & item)
            {
              ScAddr target;
              item.Get(targetAlias, target);
              uiLinks[uiLinkMap.at(linkType)].emplace_back(source, std::move(target));
            });
      }
      catch (std::exception const & e)
      {
        auto const message = std::format("{}: search by template failed: {}.", className, e.what());
        SC_LOG_ERROR(message);
        throw std::runtime_error(message);
      }
    }
  }
  return uiLinks;
}

UIComponentType HTMLTranslator::ResolveUIComponentType(ScAgentContext & context, ScAddr const & uiComponent)
{
  constexpr auto uiComponentClassAlias = "_candidate";
  ScTemplate uiComponentTemplate;
  ScAddrUnorderedSet candidates;
  UIComponentType type;
  //
  // _ui_component_class - - - - - -> uiComponent
  //
  uiComponentTemplate.Triple(uiComponentClassAlias, ScType::VarPermPosArc, uiComponent);
  try
  {
    context.SearchByTemplate(
        uiComponentTemplate,
        [&](ScTemplateSearchResultItem const & item)
        {
          ScAddr candidate;
          item.Get(uiComponentClassAlias, candidate);
          candidates.emplace(std::move(candidate));
        });
  }
  catch (std::exception const & e)
  {
    auto const message = std::format("{}: search by template failed: {}.", className, e.what());
    SC_LOG_ERROR(message);
    throw std::runtime_error(message);
  }

  for (auto const & candidate : candidates)
  {
    bool gotItem = false;
    ScTemplate filter;
    filter.Quintuple(
        candidate, ScType::VarCommonArc, "_unused", ScType::VarPermPosArc, HTMLTranslatorKeynodes::nrel_ui_value);
    try
    {
      context.SearchByTemplate(
          filter,
          [&](ScTemplateSearchResultItem const & item)
          {
            gotItem = true;
          });
      if (!gotItem)
      {
        type = HTMLTagMapper::GetUIComponentTypeByKeynodeHash().at(candidate.Hash());
        break;
      }
    }
    catch (std::exception const & e)
    {
      auto const message = std::format("{}: search by template failed: {}.", className, e.what());
      SC_LOG_ERROR(message);
      throw std::runtime_error(message);
    }
  }
  return type;
}

std::vector<std::pair<ScAddr, UIComponent>> HTMLTranslator::GetMappedUIComponents(
    ScAgentContext & context,
    ScAddrUnorderedSet const & uiComponents)
{
  std::vector<std::pair<ScAddr, UIComponent>> resolvedUIComponents;

  for (auto const & uiComponent : uiComponents)
  {
    auto type = ResolveUIComponentType(context, uiComponent);
    auto params = ParameterRetriever::GetUIComponentParams(context, uiComponent);
    constexpr auto uiComponentClassAlias = "_ui_component_class", uiComponentIDAlias = "_ui_component_id";
    ScTemplate uiComponentTemplate;
    //
    // uiComponent = = = = = => _ui_component_id
    //                  ^
    //                  |
    //
    //                  |
    //
    //                  |
    //
    //             nrel_ui_id
    //
    uiComponentTemplate.Quintuple(
        uiComponent,
        ScType::VarCommonArc,
        uiComponentIDAlias,
        ScType::VarPermPosArc,
        HTMLTranslatorKeynodes::nrel_ui_id);
    try
    {
      context.SearchByTemplate(
          uiComponentTemplate,
          [&](ScTemplateSearchResultItem const & item)
          {
            ScAddr uiComponentID;
            item.Get(uiComponentIDAlias, uiComponentID);
            std::string idValue;
            context.GetLinkContent(uiComponentID, idValue);
            auto component = UIComponent(idValue, type, std::move(params));
            resolvedUIComponents.emplace_back(uiComponent, std::move(component));
          });
    }
    catch (std::exception const & e)
    {
      auto const message = std::format("{}: search by template failed: {}.", className, e.what());
      SC_LOG_ERROR(message);
      throw std::runtime_error(message);
    }
  }
  return resolvedUIComponents;
}

std::unordered_map<UILinkType, std::vector<UILink>> HTMLTranslator::ResolveUILinks(
    ScAgentContext & context,
    std::unordered_map<UILinkType, std::vector<std::pair<ScAddr, ScAddr>>> const & uiLinks,
    std::vector<std::pair<ScAddr, UIComponent>> const & mappedUIComponents)
{
  std::unordered_map<UILinkType, std::vector<UILink>> resolvedUILinks;
  auto getID = [&](ScAddr const & node)
  {
    auto searcher = [&](std::pair<ScAddr, UIComponent> const & p)
    {
      if (p.first == node)
      {
        return true;
      }
      return false;
    };
    auto res_it = std::find_if(mappedUIComponents.cbegin(), mappedUIComponents.cend(), searcher);
    if (res_it == mappedUIComponents.cend())
    {
      auto const message = std::format("{}: link's corresponding node is not found.", className);
      SC_LOG_ERROR(message);
      throw std::runtime_error(message);
    }
    return res_it->second.ID;
  };
  for (auto const & [type, links] : uiLinks)
  {
    for (auto const & l : links)
    {
      UILink uiLink;
      uiLink.Source = getID(l.first);
      uiLink.Target = getID(l.second);
      resolvedUILinks[type].emplace_back(std::move(uiLink));
    }
  }
  return resolvedUILinks;
}

std::vector<UIComponent> HTMLTranslator::ResolveUIComponents(
    std::vector<std::pair<ScAddr, UIComponent>> && mappedUIComponents)
{
  std::vector<UIComponent> resolvedUIComponents;
  resolvedUIComponents.resize(mappedUIComponents.size());
  std::transform(
      mappedUIComponents.begin(),
      mappedUIComponents.end(),
      resolvedUIComponents.begin(),
      [](std::pair<ScAddr, UIComponent> const & p)
      {
        return p.second;
      });
  return resolvedUIComponents;
}

std::unordered_map<std::string, std::vector<std::string>> HTMLTranslator::BuildInterfaceAbstractTree(
    std::unordered_map<UILinkType, std::vector<UILink>> const & resolvedUILinks,
    std::vector<UIComponent> const & resolvedUIComponents)
{
  std::unordered_map<std::string, std::vector<std::string>> interfaceAbstractTree;
  auto const containLinks = resolvedUILinks.find(UILinkType::Contains);
  if (containLinks == resolvedUILinks.cend())
    return interfaceAbstractTree;

  for (auto const & uiLink : containLinks->second)
  {
    interfaceAbstractTree[uiLink.Source].push_back(uiLink.Target);
  }
  return interfaceAbstractTree;
}

UIComponent HTMLTranslator::GenerateFakeRootComponent(std::vector<UIComponent> const & uiComponents)
{
  UIComponent fakeRoot;
  fakeRoot.ID = "fake_root";
  fakeRoot.Type = UIComponentType::Spacer;
  std::unordered_map<UIParamType, std::string> params{
      {UIParamType::X, "0"}, {UIParamType::Y, "0"}, {UIParamType::Width, "800"}, {UIParamType::Height, "450"}};

  size_t maxWidth = 0, maxHeight = 0, minX = 0, minY = 0;
  bool firstRun = true;
  for (auto const & uiComponent : uiComponents)
  {
    auto x_it = uiComponent.Params.find(UIParamType::X);
    auto y_it = uiComponent.Params.find(UIParamType::Y);
    auto width_it = uiComponent.Params.find(UIParamType::Width);
    auto height_it = uiComponent.Params.find(UIParamType::Height);
    auto margin_it = uiComponent.Params.find(UIParamType::Margin);
    if (x_it == uiComponent.Params.cend() || y_it == uiComponent.Params.cend() || width_it == uiComponent.Params.cend()
        || height_it == uiComponent.Params.cend())
    {
      auto const message =
          std::format("{}: component {} does not have X, Y, Width or Height attribute.", className, uiComponent.ID);
      SC_LOG_ERROR(message);
      throw std::runtime_error(message);
    }
    try
    {
      auto margin = 0ul;
      if (margin_it != uiComponent.Params.cend())
      {
        margin = std::stoul(margin_it->second);
      }
      auto x = std::stoul(x_it->second);
      auto y = std::stoul(y_it->second);
      auto width = std::stoul(width_it->second);
      auto height = std::stoul(height_it->second);
      if (firstRun)
      {
        firstRun = false;
        minX = x;
        minY = y;
      }
      minX = std::min(minX, x);
      minY = std::min(minY, y);
      maxWidth = std::max(maxWidth, x + width + margin);
      maxHeight = std::max(maxHeight, y + height + margin);
    }
    catch (std::exception const & e)
    {
      auto const message =
          std::format("{}: component {} has X, Y, Width or Height with invalid value.", className, uiComponent.ID);
      SC_LOG_ERROR(message);
      throw std::runtime_error(message);
    }
  }
  params[UIParamType::X] = std::to_string(minX);
  params[UIParamType::Y] = std::to_string(minY);
  params[UIParamType::Width] = std::to_string(maxWidth - minX);
  params[UIParamType::Height] = std::to_string(maxHeight - minY);
  fakeRoot.Params = std::move(params);
  return fakeRoot;
}

std::string HTMLTranslator::GenerateParams(
    UIComponent const & parentComponent,
    UIComponent const & rootComponent,
    std::unordered_map<UIParamType, std::string> const & params,
    std::string & text,
    std::string & actionID)
{
  std::string generatedParams;
  for (auto const & [type, value] : params)
  {
    if (type == UIParamType::TextValue)
    {
      text = value;
      continue;
    }
    if (type == UIParamType::ActionId)
    {
      actionID = value;
      continue;
    }
    auto processedValue = value;
    if (type == UIParamType::Visible)
    {
      processedValue = (value == "true") ? "visible" : "hidden";
    }
    if ((type == UIParamType::MaxWidth || type == UIParamType::MaxHeight) && value == "0")
    {
      processedValue = "none";
    }
    if (type == UIParamType::BorderWidth || type == UIParamType::CornerRadius)
    {
      processedValue += "px";
    }
    if (type == UIParamType::X)
    {
      std::string suffix = "cqw";
      auto maxV = std::stod(rootComponent.Params.at(UIParamType::Width));
      auto parentV = std::stod(parentComponent.Params.at(UIParamType::X));
      auto currentV = std::stod(value);
      auto newV = 100.0 * (currentV - parentV) / maxV;
      processedValue = std::to_string(newV) + suffix;
    }
    switch (type)
    {
    case UIParamType::Width:
    {
      std::string suffix = "cqw";
      auto maxV = std::stod(rootComponent.Params.at(UIParamType::Width));
      auto currentV = std::stod(value);
      auto newV = 100.0 * currentV / maxV;
      processedValue = std::to_string(newV) + suffix;
      break;
    }
    case UIParamType::Y:
    {
      std::string suffix = "cqh";
      auto maxV = std::stod(rootComponent.Params.at(UIParamType::Height));
      auto parentV = std::stod(parentComponent.Params.at(UIParamType::Y));
      auto currentV = std::stod(value);
      auto newV = 100.0 * (currentV - parentV) / maxV;
      processedValue = std::to_string(newV) + suffix;
      break;
    }
    case UIParamType::Height:
    {
      std::string suffix = "cqh";
      auto maxV = std::stod(rootComponent.Params.at(UIParamType::Height));
      auto currentV = std::stod(value);
      auto newV = 100.0 * currentV / maxV;
      processedValue = std::to_string(newV) + suffix;
      break;
    }
    case UIParamType::FontSize:
    {
      std::string suffix = "cqmin";
      auto maxV = std::stod(rootComponent.Params.at(UIParamType::Width))
                  + std::stod(rootComponent.Params.at(UIParamType::Height));
      auto currentV = 2.0 * std::stod(value);
      auto newV = 100.0 * currentV / maxV;
      processedValue = std::to_string(newV) + suffix;
      break;
    }
    case UIParamType::Margin:
    {
      std::string suffix = "cqmin";
      auto maxV = std::stod(rootComponent.Params.at(UIParamType::Width))
                  + std::stod(rootComponent.Params.at(UIParamType::Height));
      auto currentV = std::stod(value);
      auto newV = 100.0 * currentV / maxV;
      processedValue = std::to_string(newV) + suffix;
      break;
    }
    case UIParamType::Padding:
    {
      std::string suffix = "cqmin";
      auto maxV = std::stod(rootComponent.Params.at(UIParamType::Width))
                  + std::stod(rootComponent.Params.at(UIParamType::Height));
      auto currentV = std::stod(value);
      auto newV = 100.0 * currentV / maxV;
      processedValue = std::to_string(newV) + suffix;
      break;
    }
    default:
    {
      break;
    }
    }
    auto paramTemplateIT = HTMLTagMapper::HTMLTemplateByUIParamType.find(type);

    if (paramTemplateIT != HTMLTagMapper::HTMLTemplateByUIParamType.cend())
    {
      generatedParams += "    " + std::vformat(paramTemplateIT->second, std::make_format_args(processedValue)) + "\n";
      continue;
    }
    SC_LOG(utils::ScLogLevel::Info, "Encountered attribute that is not supported in HTML, safely continue");
  }
  return generatedParams;
}

std::string HTMLTranslator::GenerateHTMLComponent(
    std::string const & componentID,
    std::string const & parentID,
    std::string const & rootID,
    std::unordered_map<std::string, std::vector<std::string>> const & interfaceAbstractTree,
    std::unordered_map<std::string, UIComponent> const & uiComponentByID,
    std::unordered_map<std::string, std::string> & actionIDbyTriggerID)
{
  std::string placeholder, text, actionID;
  auto const & children_it = interfaceAbstractTree.find(componentID);
  if (children_it != interfaceAbstractTree.cend())
  {
    for (auto const & childID : children_it->second)
    {
      auto childHTML = GenerateHTMLComponent(
          childID, componentID, rootID, interfaceAbstractTree, uiComponentByID, actionIDbyTriggerID);
      if (uiComponentByID.at(componentID).Type == UIComponentType::Select)
      {
        placeholder += HTMLTagMapper::WrapOptionComponent(
            childID, uiComponentByID.at(componentID).Params.at(UIParamType::ActionId), childHTML);
      }
      else
      {
        placeholder += childHTML;
      }
    }
  }
  auto component = uiComponentByID.at(componentID);
  auto componentTemplate = HTMLTagMapper::HTMLTemplateByUIComponentType.at(component.Type);
  auto params =
      GenerateParams(uiComponentByID.at(parentID), uiComponentByID.at(rootID), component.Params, text, actionID);
  if (uiComponentByID.at(componentID).Type == UIComponentType::Button
      || uiComponentByID.at(componentID).Type == UIComponentType::Select
      || uiComponentByID.at(componentID).Type == UIComponentType::MenuItem)
  {
    actionIDbyTriggerID.try_emplace(componentID, actionID);
  }
  placeholder += text;
  return std::vformat(componentTemplate, std::make_format_args(componentID, params, placeholder));
}

std::string HTMLTranslator::BuildHTML(
    std::unordered_map<std::string, std::vector<std::string>> && interfaceAbstractTree,
    std::vector<UIComponent> && uiComponents,
    std::unordered_map<UILinkType, std::vector<UILink>> && uiLinks)
{
  // Saving a newly created interface temporarily produces a valid model with
  // no components. Represent it as an empty page instead of leaving an
  // automatically initiated translation unfinished after an exception.
  if (uiComponents.empty())
    return HTMLTagMapper::GetFullHTML("");

  std::string result;
  std::unordered_set<std::string> rootComponents;
  std::unordered_map<std::string, UIComponent> uiComponentByID;
  std::unordered_map<std::string, std::string> actionIDbyTriggerID;
  auto fakeRoot = GenerateFakeRootComponent(uiComponents);
  uiComponentByID.emplace(fakeRoot.ID, fakeRoot);
  auto const & containLinks_it = uiLinks.find(UILinkType::Contains);
  auto const & inputLinks_it = uiLinks.find(UILinkType::Inputs);
  auto const & outputLinks_it = uiLinks.find(UILinkType::Outputs);

  for (auto & uiComponent : uiComponents)
  {
    bool isRoot = true;
    if (containLinks_it != uiLinks.cend())
    {
      for (auto const & uiLink : containLinks_it->second)
      {
        if (uiLink.Target == uiComponent.ID)
        {
          isRoot = false;
          break;
        }
      }
    }
    if (isRoot)
      rootComponents.insert(uiComponent.ID);

    auto ID = uiComponent.ID;
    uiComponentByID.emplace(std::move(ID), std::move(uiComponent));
  }

  if (rootComponents.empty())
  {
    for (auto const & [id, component] : uiComponentByID)
    {
      if (id != fakeRoot.ID)
        rootComponents.insert(id);
    }
  }

  if (rootComponents.empty())
  {
    auto const message = std::format("{}: no root components of interface were found.", className);
    SC_LOG_ERROR(message);
    throw std::runtime_error(message);
  }

  for (auto const & rootComponent : rootComponents)
  {
    result += GenerateHTMLComponent(
        rootComponent, fakeRoot.ID, fakeRoot.ID, interfaceAbstractTree, uiComponentByID, actionIDbyTriggerID);
  }

  for (auto const & [triggerID, actionID] : actionIDbyTriggerID)
  {
    if (actionID.empty())
      continue;

    std::set<std::string> inputIDs;
    std::set<std::string> outputIDs;
    if (inputLinks_it != uiLinks.cend())
    {
      for (auto const & in : inputLinks_it->second)
      {
        if (in.Source == triggerID)
          inputIDs.insert(in.Target);
      }
    }
    if (outputLinks_it != uiLinks.cend())
    {
      for (auto const & out : outputLinks_it->second)
      {
        if (out.Source == triggerID)
          outputIDs.insert(out.Target);
      }
    }

    std::vector<std::string> const orderedInputs(inputIDs.cbegin(), inputIDs.cend());
    std::vector<std::string> const orderedOutputs(outputIDs.cbegin(), outputIDs.cend());
    result += "\n" + HTMLTagMapper::AddAgentScript(triggerID, actionID, orderedInputs, orderedOutputs);
  }

  result += "\n" + HTMLTagMapper::AddInteractionLoggerScript(actionIDbyTriggerID);

  return HTMLTagMapper::GetFullHTML(result);
}
}  // namespace htmlTranslationModule
